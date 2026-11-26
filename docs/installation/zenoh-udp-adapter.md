# 基于 Zenoh 的 Liqo 数据面 UDP adapter 安装部署手册

更新时间：2026-11-25。适用安装包：`liqo-udp-adapter-7f326d88-linux-amd64`；Chart 版本 `0.1.0-zenoh.7f326d88`。本文针对当前实验实现的 **Linux amd64、每个网关一个副本**。

2026-11-25 源码增加配置副本同步与 Pod 自动重载，见第 8.1 节。此能力需要重新构建并部署修复后的 controller-manager，以及使用更新后的管理脚本；已发布的 `7f326d88` 归档不会自动获得修复。

本包在现有 Liqo WireGuard 网关中增加 `udp-adapter`、`zenoh-bridge` 两个容器，把 WireGuard 外层 UDP 报文交给 Zenoh 传输。应用仍访问原 Pod IP。Liqo 控制面、CRD、已建立的 peering 和 Zenoh router 必须事先存在，本包不重复安装它们。

**初次从原生 WireGuard 切换时执行第 1～7 节。已经安装本包的环境使用第 8 节，不重新 prepare。回滚见第 9 节，故障及证书兼容处理见第 10 节。** 除 `ssh` 内的命令外，所有操作在同一台 Linux 管理机、同一 Bash 会话执行。命令失败时先处理当前错误，不继续后续安装步骤。

## 1. 确认拓扑、工具和前置状态

本文以三个独立 K3s 集群为例：201 为 consumer/GatewayClient，202、203 为 provider/GatewayServer；沿用 **201→202、201→203** 两条 peering，不新增反向资源消费关系。

| 链路 | 201 上的 Helm release | provider 上的 Helm release | Zenoh service key |
| --- | --- | --- | --- |
| 201→202 | udp-201-202-client | udp-201-202-server | liqo-wg-201-202 |
| 201→203 | udp-201-203-client | udp-201-203-server | liqo-wg-201-203 |

安装后共四个 addon Helm release，位于各自集群 `liqo` 命名空间。Helm 管理新增 WgGateway 模板；脚本切换已有 Gateway 的模板引用，实际网关 Deployment 由 Liqo controller 创建。每条链路都需要两个模板，不能仅执行一次裸 `helm install` 就认为链路已切换。

准备以下条件后继续：

- 管理机有 Python 3.9+（仅标准库）、kubectl、Helm 3、Bash、SSH/SCP、tar、gzip、sha256sum；能通过三个管理员 kubeconfig 访问 API。示例镜像导入使用 root SSH。
- Liqo 控制面和 CRD 已安装；201→202、201→203 peering 已建立，四条 Connection Connected，四个控制面 RemoteAPIAccess Ready，物理节点 Ready。
- 待切换的 GatewayClient/GatewayServer 引用原生 `wireguard-client`/`wireguard-server` 模板；基础模板按顺序只有 `gateway`、`wireguard`、`geneve` 三个容器，模板和实际 Deployment 均为单副本，现有 fsGroup 不能与 1000 冲突。
- 三个集群的 `liqo/zenoh-config` 能连接 router，TLS 文件均位于 `/etc/zenoh/`。当前 prepare **强制要求** `config.json5`、`ca.crt`、`tls.crt`、`tls.key` 四个键；仅有 `.pem` 的控制面 Secret 先按第 10.2 节添加兼容键，不直接改名或覆盖原数据。
- router ACL 放行上表 service key 的发现、发布、订阅。每条链路在共享 Zenoh 网络中使用唯一 key；prepare 仅检查所连接集群内的模板注解，不替代全网唯一性管理。
- 原生 WireGuard UDP NodePort 保持可达，用于初始状态和回滚。安装 adapter 不会自动移除原 UDP Service 或配置网络隔离。

每条 service key 只允许一个活动服务端和一条 WireGuard 外层会话；不支持网关多副本 HA。应用可以在同一 WireGuard 隧道内使用多个内层连接。2026-10-13 的测试结果属于历史记录；证书修复的独立验收见第 11 节。

## 2. 校验安装包，建立私有工作目录

进入管理机上同时存放以下三个文件的目录：

```text
liqo-udp-adapter-7f326d88-linux-amd64-installer.tar.gz
liqo-udp-adapter-7f326d88-linux-amd64-images.tar.gz
liqo-udp-adapter-7f326d88-linux-amd64-SHA256SUMS
```

执行：

```bash
export PACKAGE_DIR="$PWD"
export PACKAGE_NAME=liqo-udp-adapter-7f326d88-linux-amd64
sha256sum -c "$PACKAGE_NAME-SHA256SUMS"
tar -xzf "$PACKAGE_NAME-installer.tar.gz"
export BUNDLE="$PACKAGE_DIR/$PACKAGE_NAME"
(cd "$BUNDLE" && sha256sum -c SHA256SUMS)
python3 "$BUNDLE/scripts/verify-package.py" "$BUNDLE" "$PACKAGE_DIR/$PACKAGE_NAME-images.tar.gz"

umask 077
export WORK="$HOME/liqo-udp-adapter-install"
export STATE="$WORK/state"
mkdir -p "$WORK/kubeconfigs" "$WORK/examples" "$WORK/backup" "$STATE"
chmod 700 "$WORK" "$WORK/kubeconfigs" "$WORK/examples" "$WORK/backup" "$STATE"
python3 "$BUNDLE/scripts/manage.py" --help
```

**检查结果：** 校验均为 OK；包验证结果为 `imageReferences: 2`、`imageConfigIDsMatch: true`；管理脚本有 prepare/install/verify/rollback 四个命令。

WORK、STATE 使用持久目录，不放在 `/tmp`。目录已有内容时先确认，不覆盖旧 kubeconfig、state 或备份。本包包括 Chart、管理/检查脚本、示例 YAML；镜像包包含 adapter/echo/probe 镜像和兼容 Zenoh bridge 镜像。原有 gateway、wireguard、geneve 镜像由控制面包提供。

## 3. 准备 kubeconfig 并检查现有 Liqo

已有管理员 kubeconfig 时，把三个文件安全保存为 `$WORK/kubeconfigs/201.yaml`、`202.yaml`、`203.yaml`，跳过下面复制步骤。新建目录可从 K3s 节点获取；以下命令会覆盖目标文件：

```bash
for node in 201 202 203; do
  ssh root@192.168.2.$node 'cat /etc/rancher/k3s/k3s.yaml' > "$WORK/kubeconfigs/$node.yaml"
  sed -i "s/127.0.0.1:6443/192.168.2.$node:6443/" "$WORK/kubeconfigs/$node.yaml"
  chmod 600 "$WORK/kubeconfigs/$node.yaml"
done
export K201="$WORK/kubeconfigs/201.yaml"
export K202="$WORK/kubeconfigs/202.yaml"
export K203="$WORK/kubeconfigs/203.yaml"

for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" get --raw=/readyz
  kubectl --kubeconfig "$config" get nodes -o wide
  kubectl --kubeconfig "$config" get connections -A
  kubectl --kubeconfig "$config" -n liqo get remoteapiaccesses
  helm --kubeconfig "$config" list -n liqo
  kubectl --kubeconfig "$config" get gatewayclients,gatewayservers -A
  kubectl --kubeconfig "$config" -n liqo get secret zenoh-config \
    -o go-template='{{range $key, $value := .data}}{{$key}}{{"\n"}}{{end}}'
done
```

**检查结果：** API 返回 ok，201 的两条 Connection 与 202/203 各一条 Connection 均 Connected；对应四个 RemoteAPIAccess Ready。Secret 只输出键名，确认第 1 节要求的四个键存在，不输出 Secret data。已有 `udp-*` release 或五容器网关时，先用原 state 走第 8 节，不执行初次 prepare。

初次切换先完成第 4 节镜像导入，再按第 7.2～7.3 节创建测试 Pod 并运行原生 UDP 基线检查；基线通过后执行第 5～6 节。保留测试 Pod，切换后重复检查；已有链路故障应先修复。

## 4. 在所有可调度节点导入镜像

管理机执行，下例覆盖三个单节点 K3s 集群：

```bash
for node in 201 202 203; do
  ssh root@192.168.2.$node 'mkdir -p /root/liqo-udp-adapter-package'
  scp "$PACKAGE_DIR/$PACKAGE_NAME-images.tar.gz" "$BUNDLE/scripts/import-images.sh" \
    root@192.168.2.$node:/root/liqo-udp-adapter-package/
  ssh root@192.168.2.$node \
    "bash /root/liqo-udp-adapter-package/import-images.sh k3s /root/liqo-udp-adapter-package/$PACKAGE_NAME-images.tar.gz"
  ssh root@192.168.2.$node 'k3s crictl images'
done
cat "$BUNDLE/images.txt"
```

**检查结果：** 每台节点能找到完整标签 `docker.io/liqo-zenoh-bundle/udp-adapter:udp-7f326d88-r1` 和 `docker.io/liqo-zenoh-bundle/zenoh-bridge-tcp:zenoh-7f326d88`，与包内 images.txt 一致。策略为 IfNotPresent，离线节点必须提前导入。

多节点环境对其他可能调度网关/测试 Pod 的物理节点重复导入；不能只把镜像导入管理机 Docker。普通 containerd 使用参数 `containerd`，Docker 运行时使用 `docker`，与 Kubernetes 实际使用的运行时保持一致。基线测试使用本包的辅助镜像，因此必须在第 7 节创建测试 Pod 前完成镜像导入。

## 5. 生成两条链路的部署配置（不持久修改集群）

**仅当第 3 节前置状态与原生 UDP 基线通过后继续。** STATE 根目录已存在，但下面两个链路子目录必须尚不存在：

```bash
python3 "$BUNDLE/scripts/manage.py" prepare --state "$STATE/201-202" \
  --client-kubeconfig "$K201" --server-kubeconfig "$K202" \
  --pair 201-202 --service-key liqo-wg-201-202
python3 "$BUNDLE/scripts/manage.py" prepare --state "$STATE/201-203" \
  --client-kubeconfig "$K201" --server-kubeconfig "$K203" \
  --pair 201-203 --service-key liqo-wg-201-203
```

**检查结果：** 两次均输出 Prepared，并通过 Helm template 和 API server dry-run；此阶段会读取集群、写本地文件、调用服务端 dry-run，但不持久创建集群资源。每个链路目录包含：

```text
state.json              # 原模板引用、原模板、预期模板、集群 ID、Gateway UID、kubeconfig 路径等
client-values.yaml      # 201 的新模板 values（JSON 格式，也是合法 YAML）
server-values.yaml      # provider 的新模板 values
client-template.yaml    # Helm 渲染结果，保留供 Liqo controller 展开的表达式
server-template.yaml
```

检查生成的 values 中 service key、镜像、五个容器和证书挂载：客户端 adapter 的 UDP 监听为 `127.0.0.1:51820`；服务端 adapter UDP 目标取 WireGuard 的真实 `--listen-port` 参数。新 bridge 以用户/组 1000 运行、Pod fsGroup 为 1000，Secret 文件权限 0440。不要手工把 Liqo `{{ ... }}` 表达式替换成猜测的值。

state 不保存 Secret data，但与 kubeconfig 一样需要保护。它和两份 values 必须成套保留；不要只改 values 后重跑 install，脚本还会用 state 中的预期模板核对实际部署。后续 install/verify/rollback 使用 **state 内保存的 kubeconfig 绝对路径**，不是重新读取 K201/K202/K203。移动 kubeconfig 前，须同步更新 state 中路径并做只读 verify。

如果 prepare 报错且没输出 Prepared，不把该目录当作完整 state 使用。即使 API dry-run 失败，本地也可能已生成部分文件；确认尚未运行 install 后，将失败目录移到备份位置，处理错误，再重新 prepare。

## 6. 安装：逐条链路切换

网关使用单副本，切换会中断该链路的数据流量，应安排维护时间。先完成 201→202 的安装，并执行第 7.3 节回包检查（使用前面保留的基线测试 Pod）；第 7.1 节的双链路 verify 要等两条都安装后再执行。第一条通过后再切换 201→203：

```bash
python3 "$BUNDLE/scripts/manage.py" install --state "$STATE/201-202"
```

201→202 实际 UDP 检查通过后再执行：

```bash
python3 "$BUNDLE/scripts/manage.py" install --state "$STATE/201-203"
```

脚本每条链路按**服务端→客户端**操作：复制 `liqo/zenoh-config` 到各自 tenant namespace → 创建/更新 addon Helm 模板 → patch 已有 Gateway 的模板引用 → 等待新五容器 Deployment Ready → 检查 Connection Connected。脚本授权 tenant namespace 的配置来源，并把副本标记为受管理。已有副本必须属于同一 pair；尚未注册的旧副本还须与源 Secret 的 Data、Type 一致，否则拒绝覆盖。已注册副本由源配置同步。

**检查结果：** 每端显示 Ready (5 containers)、Connection Connected。两条链路完成后，共四个 addon release deployed，原 Liqo release 不由本包升级。

默认 `--timeout` 为 180 秒，可按环境增加，例如在 install/verify/rollback 命令末尾加 `--timeout 300`。这个超时用于各自等待阶段，并非整个命令的总时长。进入部署阶段后异常会尝试回滚到原生网关；若 API 不可用等导致回滚也失败，须保留 state、读取日志并按第 9 节恢复，不能把异常退出当成回滚成功。Helm 的 `--atomic` 仅针对 addon release，不是整条双集群数据链路的原子事务。

## 7. 验收：配置、UDP 回包和 Zenoh 路径

### 7.1 检查部署状态

安装完两条链路后执行：

```bash
python3 "$BUNDLE/scripts/manage.py" verify --state "$STATE/201-202"
python3 "$BUNDLE/scripts/manage.py" verify --state "$STATE/201-203"
for config in "$K201" "$K202" "$K203"; do
  helm --kubeconfig "$config" list -n liqo
  kubectl --kubeconfig "$config" get connections -A
  kubectl --kubeconfig "$config" get pods -A
 done
```

**通过标准：** 201 两个网关、202/203 各一个网关均为 5/5；四条 Connection Connected；四个 addon release deployed。verify 只检查模板引用、实际 Deployment 和 Connection，**不发送应用 UDP 探测**。bridge `/readyz` 也不是完整数据链路健康检查；Pod Ready 或旧 Connected 状态都不能替代回包测试。

### 7.2 创建专用测试 Pod

原生基线、每条链路切换后和回滚后均可使用这一组测试。先把示例复制到工作目录，避免修改包内文件导致 checksum 校验失败：

```bash
for node in 201 202 203; do
  cp "$BUNDLE/examples/test-$node.yaml" "$WORK/examples/test-$node.yaml"
done
for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" get nodes -o wide
  kubectl --kubeconfig "$config" get namespace liqo-udp-adapter-test --ignore-not-found
 done
```

核对工作副本里的 `spec.nodeName`：示例为 201=`k3snode1`、202=`k3snode2`、203=`k3snode3`；其他环境改为对应真实**物理节点**，不要指定 VirtualNode。若同名测试 namespace 已存在，先确认资源属于本次测试再复用，不能覆盖或删除他人资源。

```bash
kubectl --kubeconfig "$K201" apply -f "$WORK/examples/test-201.yaml"
kubectl --kubeconfig "$K202" apply -f "$WORK/examples/test-202.yaml"
kubectl --kubeconfig "$K203" apply -f "$WORK/examples/test-203.yaml"
for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" -n liqo-udp-adapter-test wait \
    --for=condition=Ready pod --all --timeout=90s
 done
```

**检查结果：** 201 的 `udp-client`、202/203 的 `udp-echo` 均 Ready。udp-client 本身运行 echo 进程用于保持 Pod 常驻，实际发包通过下一步 exec `/udp-probe` 完成。

### 7.3 发送 UDP 请求

```bash
bash "$BUNDLE/scripts/check-udp.sh"
```

脚本从 K202/K203 动态获取 echo Pod IP，由 201 的 Pod 分别发送 64、1400、60000 字节报文，比较回包内容。每项最多尝试三次、每次超时 5 秒，失败会打印；所有六项最终通过才以 0 退出。

**通过标准：** 两条链路、三种大小共六项都有 `UDP round trip succeeded`，脚本最终退出码为 0。201→202 刚切换时，202 的结果用于判定新链路；203 此时仍走原生路径，其结果只作为对照。完成两条链路后必须再跑一次全部检查。

1400/60000 字节可能超过本环境 MTU 1340，因此探针使用 `--allow-fragmentation`。这只证明允许 IPv4 分片时的大报文能往返，不表示无需分片，也不是 100 次发包零丢失统计。曾在原生/adapter 两种路径观察到首次大报文超时；应保留重试信息，不把失败行从测试记录中剔除。

### 7.4 核对流量走向

为每条链路读取 state 定位 tenant namespace 和 Gateway，再查看客户端 WireGuard 参数、服务端 adapter 参数：

```bash
python3 - "$STATE" <<'PY'
import json, subprocess, sys
from pathlib import Path
for pair in ['201-202', '201-203']:
    state = json.loads((Path(sys.argv[1]) / pair / 'state.json').read_text())
    for role, side in state['sides'].items():
        cmd = ['kubectl', '--kubeconfig', side['kubeconfig'], '-n', side['namespace']]
        deployment = json.loads(subprocess.check_output(cmd + ['get', 'deployment', 'gw-' + side['name'], '-o', 'json']))
        print(pair, role, side['namespace'], 'gw-' + side['name'])
        for container in deployment['spec']['template']['spec']['containers']:
            if container['name'] in ['wireguard', 'udp-adapter', 'zenoh-bridge']:
                print(' ', container['name'], container.get('args', []))
PY
```

**检查结果：** 客户端 WireGuard endpoint 配置为 `127.0.0.1:51820`，不再直接指向 provider NodePort；服务端 adapter 目标为 `127.0.0.1:<实际WireGuard监听端口>`（历史现场为 51840）。同一链路两端 bridge service key 一致，两条链路 key 不同。

若需流量证据，在 UDP 检查前后读取网关 bridge 的 `/metrics`，核对对应 service 的 `zbridge_bytes_total` 增长。可从 API Pod proxy 读取，例子从 state 定位 202 服务端并查询实际网关 Pod，再执行；不要拿控制面 API bridge 的 metrics 代替：

```bash
# 示例检查 202 服务端；从这条链路的 state 读取实际 namespace 和 Gateway 名。
read -r GW_NAMESPACE GW_NAME < <(python3 - "$STATE/201-202/state.json" <<'PY'
import json, sys
with open(sys.argv[1]) as stream:
    side = json.load(stream)['sides']['server']
print(side['namespace'], side['name'])
PY
)
export GW_NAMESPACE
export POD=$(kubectl --kubeconfig "$K202" -n "$GW_NAMESPACE" get pods \
  -l "networking.liqo.io/gateway-name=$GW_NAME" --field-selector=status.phase=Running \
  -o jsonpath='{.items[0].metadata.name}')
test -n "$POD"
kubectl --kubeconfig "$K202" get --raw \
  "/api/v1/namespaces/$GW_NAMESPACE/pods/$POD:9100/proxy/metrics"
```

增长同时可能包含 WireGuard keepalive/后台流量，应结合 loopback 配置、实际 UDP 回包一起判断。不能仅依据 Pod Ready 或 UDP 回包就认定没有绕行路径。

## 8. 已安装环境：检查、重试和配置维护

已安装时使用原来的完整 state，跳过 prepare。state 与 kubeconfig 位置取自本次实际维护记录，不把 2026-10-13 的路径当成其他环境默认值。该次部署持久目录为 `/root/liqo-udp-adapter-state/20261013-pmihb9vc`，仅在原管理机、目录仍存在且引用仍有效时可复用。

```bash
# 把路径设为自己环境保存的 state 根目录，内含 201-202 和 201-203。
export STATE="$HOME/liqo-udp-adapter-install/state"
python3 "$BUNDLE/scripts/manage.py" verify --state "$STATE/201-202"
python3 "$BUNDLE/scripts/manage.py" verify --state "$STATE/201-203"
```

实际回包检查还需按第 3 节设置 K201/K202/K203，再执行第 7.2～7.3 节。更改这些环境变量不会修改 state 内部的 kubeconfig 路径，务必确认操作的是同一组集群。

普通 Gateway Pod 重建不会改变 GatewayClient/GatewayServer 对象 UID，因此不必仅因 Pod 换名重新 prepare。集群 ID 或 Gateway 对象 UID 发生变化时，旧 state 会拒绝操作；应先调查 peering 是否已被重建，不根据新 Pod 名猜测回滚引用。

同一包、同一配置安装失败后，确认 state 完整、已知故障已修复，可重跑原 install。若需更换 service key、镜像、证书策略或模板参数，先按第 9 节回滚到原生并验收，再生成新目录的 state，不能只修改旧 values。升级/替换插件前保留旧 state 及 kubeconfig；本手册不把任意跨版本升级作为已验证功能。

### 8.1 升级证书同步修复并注册已有副本

先备份原 state、values、源及副本 Secret，并部署包含本次修复的 controller-manager。新镜像使用独立标签，保留现有 Helm values、Chart 和集群 ID；不要复用旧镜像标签或重跑 prepare。再使用更新后的脚本和原 state 注册现有链路：

```bash
python3 "$BUNDLE/scripts/manage.py" sync-config --state "$STATE/201-202"
python3 "$BUNDLE/scripts/manage.py" sync-config --state "$STATE/201-203"
```

该命令核对集群/Gateway UID、当前模板引用及 pair 归属，保留模板与 Helm release；仅注册和同步配置。namespace 必须带 `liqo.io/tenant-namespace=true`，管理员在其上授权 `liqo.io/zenoh-config-source=liqo/zenoh-config`。副本同时需要同名来源注解和 `liqo.io/zenoh-config-managed=true` 标签。普通租户 Secret 写入者不能通过自行标记副本获取集群凭据。

注册后，更新对应集群的 `liqo/zenoh-config` Data 会同步到该集群已注册副本，包括删除的键；controller-manager 为控制面 backend/listener 及使用副本的 WireGuard gateway 更新 PodTemplate 校验和，触发正常滚动更新。仅修改 Secret metadata 不触发重启。首次升级和注册也会滚动一次，单副本网关和 bridge 会短暂中断流量，须等待新 Pod Ready 并执行控制面协议与 UDP 回包验收。

这项修复负责分发和重新加载已有有效配置，证书签发、CA 迁移及 router ACL 变更仍由管理员协调。客户端证书/私钥要一次更新；保留兼容别名时也应一起更新。新证书须被当前 router 的 CA 和 ACL 接受。不可变副本会报告错误并保留原内容，需要管理员处理，不会阻止其他可写副本同步。

## 9. 回滚到原生 WireGuard

回滚同样会短暂中断流量。确认原生 UDP NodePort 仍可达，并保留测试 Pod。按链路逆序执行：

```bash
python3 "$BUNDLE/scripts/manage.py" rollback --state "$STATE/201-203"
python3 "$BUNDLE/scripts/manage.py" rollback --state "$STATE/201-202"
```

每条链路内部按**客户端→服务端**恢复原模板引用，等待三容器 Deployment Ready，之后卸载两个 addon Helm release；仅删除由本 state 创建、且 pair 注解匹配的 tenant Secret 副本。预先存在的 Secret 副本保留，并恢复本 state 新增的注册标签/注解；已同步的证书数据保留。仅撤销本 state 创建、且没有其他受管理副本使用的 namespace 授权，保留原有授权。核心 Secret、peering、控制面、CRD、router 保留。

**通过标准：** 四个网关恢复 3/3，四条 Connection Connected，四个 addon release 从 Helm 列表消失，再运行 `bash "$BUNDLE/scripts/check-udp.sh"` 检查原生 UDP 回包。回滚后 verify 会报告未使用 addon 模板，这是预期结果，不用它作为原生状态验收命令。

重新安装相同配置可对保留的同一 state 执行第 6 节 install。不要先直接 `helm uninstall udp-*`：仍被 Gateway 引用的模板可能被提前删除。也不要把其他 workload 改为依赖本包创建的 tenant Secret 后再回滚。

测试完毕，仅删除确认属于本次专用测试的 namespace：

```bash
for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" delete namespace liqo-udp-adapter-test
 done
```

清理测试资源不卸载 adapter。若此前使用了他人同名 namespace，不执行整 namespace 删除。

## 10. 故障处理与证书兼容

### 10.1 按错误处理，不删除 state 猜测重试

| 现象/错误 | 处理 |
| --- | --- |
| state directory already exists | 已安装/已完成 prepare 用原目录 install/verify/rollback；未完成 prepare 的目录先保留到备份，再重新生成。 |
| prepare requires native wireguard templates | 用原 state 回滚已安装插件；其他自定义模板不在此包初次 prepare 支持范围。 |
| service key already reserved | 检查已有模板和链路归属；全网使用唯一 key，不盲删已有模板。 |
| requires one replica / fsGroup conflicts | 核对原生模板与实际 Deployment，只在维护方案明确时调整；不要扩容本 adapter 为 HA。 |
| Zenoh Secret requires ... | 核对四个必需键；控制面使用 .pem 时按 10.2 处理，配置是 JSON5，不用普通 JSON 解析器验证它。 |
| unmanaged tenant Secret differs / not owned by this pair | 核对 pair 注解及旧副本的 Data、Type；脚本拒绝接管不明归属或内容不同的旧副本。备份并处理归属/差异后再注册，不直接添加受管理标签绕过检查。 |
| ImagePullBackOff | 在 Pod 实际物理节点的 Kubernetes CRI 补导镜像，检查完整标签和 amd64 架构。 |
| Ready 但 UDP 超时 | 查 bridge、adapter 日志、router ACL、真实 endpoint、路由和 MTU；网关重建后可能尚在恢复，不能把有限重试当作无丢包保障。 |
| cluster ID changed / gateway recreated | 核对 Gateway 对象及原 peering，不按 Pod UID 重写 state；先调查与旧安装的关系。 |
| gateway reference changed externally | 脚本拒绝覆盖手工修改；确认新旧引用归属后制定恢复方案，不直接篡改备份引用。 |

定位命名空间和 Deployment 可用第 7.4 节 state 查询。下面仅为 202 的网关日志示例，先在第 7.4 节设置实际 GW_NAMESPACE 和 POD：

```bash
kubectl --kubeconfig "$K202" -n "$GW_NAMESPACE" describe pod "$POD"
kubectl --kubeconfig "$K202" -n "$GW_NAMESPACE" logs "$POD" -c zenoh-bridge --tail=100
kubectl --kubeconfig "$K202" -n "$GW_NAMESPACE" logs "$POD" -c udp-adapter --tail=100
kubectl --kubeconfig "$K202" -n "$GW_NAMESPACE" get events --sort-by=.lastTimestamp
```

安装失败后先核对是否真的回滚成功：若网关为 3/3、原生回包通过，可修复问题后重试；若仍为 5/5、Pending 或引用异常，保留完整 state，按第 9 节恢复并检查异常。--atomic 不能替代这些检查。

### 10.2 控制面仅有 .pem 键时添加兼容键（可选维护步骤）

本步骤只用于 `liqo/zenoh-config` 已能正常连接 router，但缺少 prepare 要求的 `.crt` 键。**在 prepare/安装前执行**；保留原 JSON5 和原文件键不变，仅添加同内容别名。因此原来引用 `/etc/zenoh/ca.pem`、`cert.pem`、`key.pem` 的配置仍能工作。若已经安装或 tenant 副本已存在，先按其归属处理同步问题，不直接执行这一分支。

以 201 为例，其他集群分别使用 K202/K203 和独立备份文件。备份/patch 文件含敏感数据，保持 WORK 私有与 `umask 077`：

```bash
kubectl --kubeconfig "$K201" -n liqo get secret zenoh-config -o json > "$WORK/backup/zenoh-config-201.json"
python3 - "$WORK/backup/zenoh-config-201.json" > "$WORK/backup/alias-201.json" <<'PY'
import json, sys
with open(sys.argv[1]) as stream:
    data = json.load(stream)['data']
patch = {}
for target, source in [('ca.crt', 'ca.pem'), ('tls.crt', 'cert.pem'), ('tls.key', 'key.pem')]:
    if target not in data:
        if source not in data:
            raise SystemExit('缺少可复制的源证书键：' + source)
        patch[target] = data[source]
json.dump({'data': patch}, sys.stdout)
PY
kubectl --kubeconfig "$K201" -n liqo patch secret zenoh-config --type=merge \
  --patch-file "$WORK/backup/alias-201.json"
```

完成后重做第 3 节键名检查，确认控制面仍正常；再继续 prepare。此操作不生成新证书，不改变 router 认证策略；不要把任意不同证书填入别名。旧 controller-manager 仍需手动同步与重载；升级修复并按第 8.1 节注册后，由控制器完成副本同步和 Pod 重载。

## 11. 历史验证与能力边界

2026-10-13 两条链路稳定阶段均通过 64 字节 100/100、1400/60000 字节各 30/30；回滚、重装及控制面协议复查通过。重建 202 服务端网关后，首轮 64 字节为 94/100（前六次各 2 秒超时），随后自动恢复；完整复测再次全部回包。不能把这段历史解释为重建无中断或固定 12 秒内必恢复。

现场记录见仓库 `docs/installation/udp-adapter-201-202-203.md` 及 `docs/installation/results/2026-10-13-udp-adapter/`，已发布包也有 verification 记录。证书同步修复的 2026-11-25 验收记录另存于 `docs/installation/results/2026-11-25-zenoh-certificate-sync/`，不改写历史验收结论。

此实验 adapter 使用最近一个本地 UDP peer，缺少独立全链路健康探针和拥塞队列管理；高负载、弱网和 TCP 队头阻塞可能导致 UDP 丢包。未验证生产高可用或长期负载；证书分发/重载验收不代表自动签发或 CA 无中断迁移。对运行环境的后续变更，应重新执行本次实际状态和流量验收。
