Lazycat应用导游
------------------

# 为什么要有这个应用
Lazybox的所有应用都是为其客户端准备的，也就是说，如果你的台式机没有安装Lazybox的应用，那么它的那些应用你是用不了的。这个软件就是要解决这个问题。

# 使用本应用的先决条件
1. 你要有自己局域网内的 DNS 服务器，然后为所有的Lazycat的应用指定一个子域名。我们以后就用 lazybox 来表示这个域名。假设你家的域名是 example.com，那么如果一切运行正常，你就应该可以用 gitlab.lazybox.example.com 来访问Lazycat的 gitlab应用。
2. 设置局域网或者你本机的路由，将172.28.0.0/22(此外存疑，希望官方能做解释)设为 `via` lazycat的IP地址。
3. 你必须安装 Lazybox 官方的 '局域网端口转发工具'
4. 你必须要有一台空余的，能运行docker或者podman的机器。我们要在这台机器上安装一个coredns。

## 解决的思路
1. 我们会以 官方的"局域网端口转发工具"为起点，通过解释他的配置文件来获取系统启动了哪些应用，转发了那些端口。此时我们会
  ![example](portmapper-example.png)

    1. 用每个转发配置的"Remark"字段来表示域名。
    2. 假设所有的应用都是http服务
    3. 未经转发配置的端口则保持不变。

       假设我们的gitea应用，配置转发了3000端口，此外它还监听22端口。当我们的服务启动之后，你应该可以使用 http://gitea.lazybox.example.com 访问gitea的页面，而这个域名的22号端口也同时打开。

2. 我们的服务以 systemd timer的形式定时启动一个脚本。它会运行一些命令，并且通过分析命令的输出，结合端口转发工具的配置文件，找出目前哪些服务正在运行，它们运行在哪个IP地址，通过哪个接口转发 .....，然后
    1. 调整 iptables 规则
    2. 用 etcdctl 的方式更新coredns的后端

# 部署

## 启动 coredns

在理想情况下，这个服务当然是在 lazycat 的服务器上启动。但是由于懒猫已经运行了一个侦听 0.0.0.0/53 的服务，因此只能再找一台机器。我们推荐以 `docker-compose` 的方法部署这个服务，当然你也自己来。由于 DNS 服务器需侦听 tcp/udp 53，因此你必须以 root的身份启动容器。

创建一个目录，然后将 `docker-compose.yml` 和 `Corefile` 拷贝入此目录，同时再创建 `etcd-data` 目录

```
# ls -l
total 12
-rw-r--r-- 1 root root  182 Nov 25 17:14 Corefile
-rw-r--r-- 1 root root  852 Nov 25 20:23 docker-compose.yml
drwxr-xr-x 2 root root 4096 Nov 25 17:15 etcd-data
# podman-compose up -d
```
或者`docker-compose` 也行

然后测试一下
```
$ etcdctl --endpoints=coredns.example.com:2379 put /skydns/com/example/lazybox/wechat '{"host": "172.28.0.194"}'
OK
$ etcdctl --endpoints=coredns.example.com:2379 get /skydns/com/example/lazybox/wechat
/skydns/net/jhuang/lazycat/wechat
{"host": "172.28.0.194"}
```

## 安装 systemd units
1. 我们的脚本以`pg-docker` 的方式运行 `etcdctl`， 因此你需要 `pg-docker pull quay.io/coreos/etcd:v3.5.4`
2. 将 `systemd` 目录下的 `service-exporter.timer` 与 `service-exporter.service` 拷贝入 `/etc/systemd/system` 目录
3. 修改 `service-exporter.service`，你需要调整`Environment` 以及 `ExecStart` 里面的脚本的路径
4. `systemctl daemon-relaod`, 然后 `systemctl enable --now service-exporter.timer`
