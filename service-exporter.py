#!/root/service-tour-guide/.venv/bin/python
import json
import shlex
import os
import sys
import socket
import itertools
import logging
from argparse import ArgumentParser
from subprocess import check_output, run, Popen, PIPE
from dataclasses import dataclass
from xml.etree import ElementTree as ET


LZC_IPADDR_RANGE = os.environ.get("LZC_IPADDR_RANGE", "172.28.0.0/22")
ETCD_HOST = os.environ.get("ETCD_HOST", "etcd.example.com")
SUBDOMAIN = os.environ.get("SUBDOMAIN", "lazybox.example.com")

SERVICE_MANIFEST = "/lzcsys/data/appvar/cloud.lazycat.app.forward/forward.json"
INGRESS_INTERFACE = "enp2s0"
IPT_CHAIN_NAME = "SERVICE_EXPOSER"


logging.basicConfig(
    stream=sys.stdout,
    format="[%(asctime)s %(levelname)s] %(message)s", 
    level=logging.INFO
)

@dataclass
class Service:
    addr: str 
    port: int
    name: str


@dataclass
class Endpoint:
    ipaddr: str
    port: int


def get_service_manifest() -> list[Service]:
    def rephrase(addr):
        return '.'.join(addr.split('.')[1:-1])
    result = []
    for o in json.load(open(SERVICE_MANIFEST)):
        result.append(
            Service(
                addr=rephrase(o["target_ingress"]["addr"]), 
                port=o["target_ingress"]["port"], 
                name=o["comment"]
            )
        )
    return result


def get_container_manifest() -> list[dict]: 
    ctnids = check_output(shlex.split("/lzcsys/bin/lzc-docker ps -q"), text=True)
    proc = run(
        shlex.split("xargs /lzcsys/bin/lzc-docker inspect"), 
        input=ctnids, 
        capture_output=True, 
        text=True, 
        check=True 
    )
    return json.loads(proc.stdout)    


def is_port_open(host, port, timeout=0.2):
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        result = sock.connect_ex((host, port))
        if result == 0:
            return True
        else:
            return False
    except socket.error:
        return False
    finally:
        sock.close()


def get_svc_ctn_pair() -> dict[str, Endpoint]:
    def match_func(svc: Service, ctn: dict) -> bool:
        return ctn['Config']['Labels']['lzcapp.app-id']  == svc.addr

    def get_ipaddr(c: dict)-> str: 
        nets = c['NetworkSettings']['Networks']
        try:
            k = next(k for k in nets.keys() if 'default' in k)
            return nets[k]['IPAddress']
        except StopIteration:
            return '127.192.168.1'

    def get_fwd_spec(c: dict)-> dict:
        return c['NetworkSettings']['Ports']
        
    result = {}
    svcs = get_service_manifest()
    ctns = get_container_manifest()
    for s, c in itertools.product(svcs, ctns):
        ep = Endpoint(ipaddr=get_ipaddr(c), port=s.port)
        if match_func(s, c) and is_port_open(ep.ipaddr, ep.port, 0.2):
            result[s.name] = ep
    return result


def get_service_by_name(name: str) -> Service:
    return next(s for s in get_service_manifest() if s.name == name)


def get_iptables_config() -> ET.Element: 
    iptsave = Popen(["iptables-save"], stdout=PIPE)
    iptxml = run(["iptables-xml"], stdin=iptsave.stdout, capture_output=True, text=True)
    return ET.fromstring(iptxml.stdout)


def get_interface_by_ip(ipaddr: str) -> str: 
   output = check_output(shlex.split(f"ip r get {ipaddr}"), text=True)
   line = output.splitlines()[0]
   return next(x for x in line.split() if x.startswith("lzc-br-"))


def get_iptables_commands(
        xdoc: ET.Element=get_iptables_config(), 
        expstate: dict[str, Endpoint]=get_svc_ctn_pair().values()
    ) -> list[str]: 

    def is_expected(ep: Endpoint) -> bool:
        return ep in expstate.values()

    xdoc = get_iptables_config()
    commands = []

    flt = xdoc.find('./table[@name="filter"]')    
    svcxprt = flt.find(f'./chain[@name="{IPT_CHAIN_NAME}"]')
    forward = flt.find('./chain[@name="FORWARD"]')
    rulejmp = forward.find(f'./rule/actions/call/{IPT_CHAIN_NAME}')

    if svcxprt is None:
        commands.append(f"iptables -t filter -N {IPT_CHAIN_NAME}")
    else:
        commands.append(f"iptables -t filter -F {IPT_CHAIN_NAME}")
    if rulejmp is None: 
        commands.append(f"iptables -t filter -I FORWARD -i {INGRESS_INTERFACE} -d {LZC_IPADDR_RANGE} -j {IPT_CHAIN_NAME}")

    nat = xdoc.find('./table[@name="nat"]')    
    svcxprt = nat.find(f'./chain[@name="{IPT_CHAIN_NAME}"]')
    prerout = nat.find('./chain[@name="PREROUTING"]')
    rulejmp = prerout.find(f'./rule/actions/call/{IPT_CHAIN_NAME}')

    if svcxprt is None:
        commands.append(f"iptables -t nat -N {IPT_CHAIN_NAME}")
    else:
        commands.append(f"iptables -t nat -F {IPT_CHAIN_NAME}")
    if rulejmp is None: 
        commands.append(f"iptables -t nat -I PREROUTING -d {LZC_IPADDR_RANGE} -j {IPT_CHAIN_NAME}")

    for ep in expstate:
        commands.append(f"iptables -t filter -I {IPT_CHAIN_NAME} -i {INGRESS_INTERFACE} -o {get_interface_by_ip(ep.ipaddr)} -j ACCEPT")
        commands.append(f"iptables -t nat -I {IPT_CHAIN_NAME} -p tcp -d {ep.ipaddr} --dport 80 -j DNAT --to-destination :{ep.port}")
        commands.append(f"iptables -t nat -I {IPT_CHAIN_NAME} -p tcp -d {ep.ipaddr} --dport 443 -j DNAT --to-destination :{ep.port}")

    return commands


def get_etcdctl_commands() -> list[list[str]]: 
    result = []
    cmdbase = f"/lzcsys/bin/pg-docker run --net host --rm --name updatedns quay.io/coreos/etcd:v3.5.4 etcdctl --endpoints={ETCD_HOST}:2379"
    basepath = "/".join(SUBDOMAIN.split(".")[::-1])
    basepath = f"skydns/{basepath}"
    for name, ep in get_svc_ctn_pair().items(): 
        value = dict(host=ep.ipaddr, ttl=60)
        path = f"/{basepath}/{name.lower()}"
        cmd = shlex.split(f"{cmdbase} put {path}")
        cmd.append(json.dumps(value))
        result.append(cmd)
    return result


def main():
    parser = ArgumentParser()
    parser.add_argument("-n", "--dry-run", action="store_true", default=False, help="dry run")
    args = parser.parse_args()

    def exec_and_log(cmd):
        if type(cmd) is str:
            cmd = shlex.split(cmd)
        logging.info(shlex.join(cmd))
        if not args.dry_run:
            run(cmd)    
    
    for cmd in get_etcdctl_commands():
        exec_and_log(cmd)
    for cmd in get_iptables_commands():
        exec_and_log(cmd)


if __name__ == "__main__":
    main()
