# 基于 Zenoh 的 Liqo 控制面安装手册

更新时间：2026-11-25。适用安装包：`liqo-zenoh-controlplane-7f326d88-linux-amd64`，Chart 版本 `0.1.0-zenoh.7f326d88`。

2026-11-25 源码增加 Zenoh 配置内容校验和：更新 `liqo/zenoh-config` Data 后，控制器滚动更新 backend/listener，使 bridge 加载新证书；仅更新 metadata 不重启。需要重新构建、以独立镜像标签部署修复后的 controller-manager，已发布的旧归档不包含该能力。首次升级会滚动一次，单副本 bridge 会短暂中断。证书签发、CA 和 router ACL 变更仍由管理员负责；UDP adapter 的副本注册和同步见其手册第 8.1 节。

本手册以三个独立 K3s 集群为例：201 消费 202、203 的资源，即 **201→202、201→203**。控制面通过 Zenoh 访问远端 Kubernetes API；应用数据面仍使用 Liqo 的 WireGuard、GENEVE、Fabric 和 IPAM。UDP adapter 使用独立安装包，不在本手册的新装流程中安装。

**新装按第 1～8 节执行。已有 Liqo 或 UDP adapter 的环境，先阅读第 10 节，不能把新装流程当作清理脚本。** 下文所有命令默认在同一台 Linux amd64 管理机、同一个 Bash 会话执行；只有 `ssh` 中的命令在对应节点执行。

## 1. 确认环境和网络

| 集群地址 | 角色 | Pod CIDR | Service CIDR |
| --- | --- | --- | --- |
| 192.168.2.201 | consumer | 10.42.0.0/16 | 10.43.0.0/16 |
| 192.168.2.202 | provider | 10.44.0.0/16 | 10.45.0.0/16 |
| 192.168.2.203 | provider | 10.46.0.0/16 | 10.47.0.0/16 |

这是 2026-10-13 现场验证的地址规划；其他环境须核对实际配置后修改 values，不能照搬 CIDR。各集群 Pod/Service 网段以及物理网络、其他保留网段应避免冲突。本文不改变 K3s 或 CNI 的网段。

准备以下条件后继续：

- 管理机有 Bash、Python 3、kubectl、Helm 3、SSH/SCP、tar、gzip、sha256sum，可用 root SSH 登录三个示例节点。本次历史验证使用 Helm v3.16.4、K3s v1.32.13+k3s1。
- 三个集群的物理节点 Ready；管理机能通过 kubeconfig 中的地址访问各自 API Server，并通过正常 TLS 校验。
- 每个集群已能连接外部 Zenoh router。router 和它的配置、ACL、CA/客户端证书由环境提供，本包不安装 router。
- router 的 ACL 允许控制面 bridge 的发现、发布、订阅。控制面 bridge 以实际 Liqo Cluster ID 作为服务标识；新装后 ID 在第 6 节读取，如 ACL 按 ID 限定，须在第 7 节之前更新。
- 管理机能访问发起集群的 listener TCP NodePort。原生数据面还要求节点间 WireGuard UDP NodePort 可达；控制面走 Zenoh 不会消除这项数据面要求。
- 多节点集群须在所有可能调度 Liqo、bridge、Gateway、Virtual Kubelet 的节点导入镜像。Kubernetes/CNI 的基础镜像和业务镜像由环境提供。

安装包包含固定版本 Chart、29 个 CRD、改造版 `liqoctl`、示例和脚本；另有含 14 个运行镜像的离线镜像包。bridge 复用预构建的 `compat-1.10` 镜像，其实际版本和 image ID 见 `manifest.json`。本包关闭 telemetry 和 CRD upgrade hook。

## 2. 校验安装包并建立工作目录

在管理机进入存放以下三个文件的目录：

```text
liqo-zenoh-controlplane-7f326d88-linux-amd64-installer.tar.gz
liqo-zenoh-controlplane-7f326d88-linux-amd64-images.tar.gz
liqo-zenoh-controlplane-7f326d88-linux-amd64-SHA256SUMS
```

执行：

```bash
export PACKAGE_DIR="$PWD"
export PACKAGE_NAME=liqo-zenoh-controlplane-7f326d88-linux-amd64
sha256sum -c "$PACKAGE_NAME-SHA256SUMS"
tar -xzf "$PACKAGE_NAME-installer.tar.gz"
export BUNDLE="$PACKAGE_DIR/$PACKAGE_NAME"
(cd "$BUNDLE" && sha256sum -c SHA256SUMS)

umask 077
export WORK="$HOME/liqo-zenoh-install"
mkdir -p "$WORK/kubeconfigs" "$WORK/values" "$WORK/remote-api" "$WORK/tls"
chmod 700 "$WORK" "$WORK/kubeconfigs" "$WORK/values" "$WORK/remote-api" "$WORK/tls"
export CHART="$BUNDLE/charts/liqo-zenoh-controlplane-0.1.0-zenoh.7f326d88.tgz"
helm version --short
"$BUNDLE/bin/liqoctl" peer --help
```

**检查结果：** 外部两个归档及包内文件校验均为 `OK`，Chart 存在，CLI 帮助包含 `--remote-zenoh-listener-address`。不要用系统中未改造的 `liqoctl` 代替包内 CLI。工作目录保存 kubeconfig、证书和回滚备份，不放进公开安装包。已有同名工作目录时先确认其中内容，避免覆盖原记录。

## 3. 准备三个集群的 kubeconfig

新建工作目录时，可从各 K3s 节点复制配置；已有可用的管理员 kubeconfig 可直接保存到同名路径，跳过复制命令。下面复制操作会覆盖目标文件。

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
  helm --kubeconfig "$config" list -A
 done
```

**检查结果：** 三个 API 返回 `ok`、物理节点 Ready。新装环境不应存在旧 Liqo release 或 Liqo 自定义资源；存在时转第 10 节。证书校验失败应修正 API 地址/证书，不使用跳过 TLS 校验的方式继续。

后续安装脚本使用 `KUBECONFIG` 环境变量。Helm 不会自动读取 K3s 的 `/etc/rancher/k3s/k3s.yaml`；本文始终明确指定配置，避免操作错集群。

## 4. 导入离线镜像

在管理机执行，下例适用于三个单节点 K3s 集群：

```bash
for node in 201 202 203; do
  ssh root@192.168.2.$node 'mkdir -p /root/liqo-zenoh-package'
  scp "$PACKAGE_DIR/$PACKAGE_NAME-images.tar.gz" \
    "$BUNDLE/scripts/import-images.sh" root@192.168.2.$node:/root/liqo-zenoh-package/
  ssh root@192.168.2.$node \
    "bash /root/liqo-zenoh-package/import-images.sh k3s /root/liqo-zenoh-package/$PACKAGE_NAME-images.tar.gz"
  ssh root@192.168.2.$node 'k3s crictl images'
 done
cat "$BUNDLE/images.txt"
```

**检查结果：** 每台目标节点成功导入 `images.txt` 中的 14 个镜像，名称和标签保持一致。多节点环境对其余可调度节点重复此步骤。普通 containerd 使用脚本参数 `containerd`，Docker 运行时使用 `docker`；应使用 Kubernetes 实际采用的运行时，不能仅导入管理机的 Docker。

## 5. 准备 values 和 Zenoh Secret

### 5.1 复制并核对 values

```bash
for node in 201 202 203; do
  cp "$BUNDLE/examples/values-$node.yaml" "$WORK/values/$node.yaml"
  cat "$WORK/values/$node.yaml"
done
```

逐项确认 `apiServer.address`、`ipam.podCIDRs`、`ipam.serviceCIDR` 和 `ipam.reservedSubnets`。示例已保留物理网段 `192.168.2.0/24`；按实际环境补充其他需要排除的网段。本次三个 values 与第 1 节表格一致。

### 5.2 为每个集群准备 router 配置和证书

每个集群使用自己的目录和客户端证书。先复制示例：

```bash
for node in 201 202 203; do
  mkdir -p "$WORK/tls/$node"
  cp "$BUNDLE/examples/zenoh-config.json5" "$WORK/tls/$node/config.json5"
done
```

分别编辑三个 `config.json5`：把 `ZENOH_ROUTER_HOST:7447` 替换为对应 router 的真实可达地址，按环境调整认证配置。配置是 **JSON5**，不要求能被普通 JSON 解析器读取。TLS 服务端证书须匹配连接地址中的主机名/IP；保持名称校验启用。

按示例配置，将 router CA、该集群客户端证书和私钥放为：

```text
$WORK/tls/201/config.json5、ca.pem、cert.pem、key.pem
$WORK/tls/202/config.json5、ca.pem、cert.pem、key.pem
$WORK/tls/203/config.json5、ca.pem、cert.pem、key.pem
```

bridge 内挂载路径为 `/etc/zenoh/`，因此示例引用 `/etc/zenoh/ca.pem`、`cert.pem`、`key.pem`。如果复用现场原有的 `ca.crt`、`tls.crt`、`tls.key`，必须同时保留原 Secret 的全部文件名、内容以及 config.json5 引用，不能只改文件名。已有有效 `liqo/zenoh-config` 时直接复用，不执行下面的创建命令。

准备完成后，在管理机为尚无 Secret 的集群创建：

```bash
for node in 201 202 203; do
  config="$WORK/kubeconfigs/$node.yaml"
  kubectl --kubeconfig "$config" create namespace liqo --dry-run=client -o yaml | \
    kubectl --kubeconfig "$config" apply -f -
  kubectl --kubeconfig "$config" -n liqo create secret generic zenoh-config \
    --from-file=config.json5="$WORK/tls/$node/config.json5" \
    --from-file=ca.pem="$WORK/tls/$node/ca.pem" \
    --from-file=cert.pem="$WORK/tls/$node/cert.pem" \
    --from-file=key.pem="$WORK/tls/$node/key.pem"
done
```

上述循环适用于三个集群都没有该 Secret 的情况；部分集群已有时，仅对缺少 Secret 的节点执行。不要覆盖正在使用的证书。

**检查结果：** 三个集群均能读取到 Secret 对象：

```bash
for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" -n liqo get secret zenoh-config
 done
```

## 6. 安装控制面

三个集群逐个执行；前一个失败时先排障，不继续后续 peering：

```bash
KUBECONFIG="$K201" bash "$BUNDLE/scripts/install.sh" "$WORK/values/201.yaml"
KUBECONFIG="$K202" bash "$BUNDLE/scripts/install.sh" "$WORK/values/202.yaml"
KUBECONFIG="$K203" bash "$BUNDLE/scripts/install.sh" "$WORK/values/203.yaml"
```

脚本顺序为：检查 Secret → Helm 渲染 → server-side apply 全量 CRD → 等待 CRD Established → `helm upgrade --install liqo --skip-crds --wait --timeout 10m`。它不创建 Secret、不导入镜像，也不创建 peering；Helm 安装没有开启 `--atomic`，失败后可能保留已创建资源，应先查看状态。

CRD 单独 apply 是本安装包的管理方式，并非 Helm 不能安装子 Chart 的 CRD。这样可在 Helm 升级前明确更新 CRD schema；Helm 普通升级不会自动更新 `crds/` 中已有 schema。出现字段管理冲突时先确认资源归属，不直接加 `--force-conflicts`。

检查三个集群：

```bash
for config in "$K201" "$K202" "$K203"; do
  helm --kubeconfig "$config" status liqo -n liqo
  kubectl --kubeconfig "$config" -n liqo get pods
  kubectl --kubeconfig "$config" wait --for=condition=Established \
    crd/remoteapiaccesses.core.liqo.io --timeout=120s
 done
export ID201=$(kubectl --kubeconfig "$K201" -n liqo get cm liqo-clusterid-configmap -o jsonpath='{.data.CLUSTER_ID}')
export ID202=$(kubectl --kubeconfig "$K202" -n liqo get cm liqo-clusterid-configmap -o jsonpath='{.data.CLUSTER_ID}')
export ID203=$(kubectl --kubeconfig "$K203" -n liqo get cm liqo-clusterid-configmap -o jsonpath='{.data.CLUSTER_ID}')
printf '201=%s\n202=%s\n203=%s\n' "$ID201" "$ID202" "$ID203"
```

**检查结果：** 三个 release 为 `deployed`，长驻 Pod Ready（已完成的 Job 可为 Completed），三个 Cluster ID 非空且不同。此时尚未创建 RemoteAPIAccess，没有 API backend/listener 属于正常现象。重装后 ID 可能变化，始终使用刚查询的值。

## 7. 建立四条 API 通路和两条 peering

### 7.1 创建双向 RemoteAPIAccess

控制面访问需要 201↔202、201↔203 四个方向的 RemoteAPIAccess；资源消费只创建 201→202、201→203 两条 peering。两者数量不同是预期行为。双方都创建访问对象，才能启动各自的 API backend/listener。

下面函数生成并应用 YAML；每个对象的 `remoteClusterID` 都是**对方** ID。仅在本手册的新装流程中使用；已有同目标的 RemoteAPIAccess 时复用原对象，避免重复创建。

```bash
create_api_access() {
  local config="$1" name="$2" remote_id="$3"
  cat > "$WORK/remote-api/$name.yaml" <<YAML
apiVersion: core.liqo.io/v1beta1
kind: RemoteAPIAccess
metadata:
  name: $name
  namespace: liqo
spec:
  remoteClusterID: $remote_id
YAML
  kubectl --kubeconfig "$config" apply -f "$WORK/remote-api/$name.yaml"
}
create_api_access "$K201" remote-201-to-202 "$ID202"
create_api_access "$K202" remote-202-to-201 "$ID201"
create_api_access "$K201" remote-201-to-203 "$ID203"
create_api_access "$K203" remote-203-to-201 "$ID201"

for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" -n liqo wait remoteapiaccess --all \
    --for=condition=Ready --timeout=5m
  kubectl --kubeconfig "$config" -n liqo get remoteapiaccesses
  kubectl --kubeconfig "$config" -n liqo get pods,services
 done
```

**检查结果：** 201 有 2 个 Ready 对象，202/203 各 1 个；每个集群有 `liqo-zenoh-api-backend`，201 有两个 listener，202/203 各一个。Ready 反映本地 Deployment 可用和 NodePort 已分配，不能独立证明跨 router 的远端 API 已连通；还须执行后面的 peering 和协议验收。

### 7.2 查询 201 的 listener NodePort

```bash
export PORT201_202=$(kubectl --kubeconfig "$K201" -n liqo get service \
  "liqo-zenoh-api-listener-$ID202" -o jsonpath='{.spec.ports[0].nodePort}')
export PORT201_203=$(kubectl --kubeconfig "$K201" -n liqo get service \
  "liqo-zenoh-api-listener-$ID203" -o jsonpath='{.spec.ports[0].nodePort}')
printf '201→202 listener=192.168.2.201:%s\n201→203 listener=192.168.2.201:%s\n' \
  "$PORT201_202" "$PORT201_203"
```

`--remote-zenoh-listener-address` 指向**发起集群 201** 中负责访问目标的 listener：

| peering | 本地 kubeconfig | 远端 kubeconfig | listener 地址 |
| --- | --- | --- | --- |
| 201→202 | K201 | K202 | 192.168.2.201:$PORT201_202 |
| 201→203 | K201 | K203 | 192.168.2.201:$PORT201_203 |

NodePort 每次安装后重新查询，不能照抄旧记录。远端 kubeconfig 的 `server` 仍保持远端 API 地址，不能替换为 listener 地址，否则会破坏原来的 TLS 身份校验关系。

### 7.3 在管理机发起 peering

```bash
env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
  -u all_proxy -u ALL_PROXY \
  "$BUNDLE/bin/liqoctl" peer --kubeconfig "$K201" --remote-kubeconfig "$K202" \
  --remote-zenoh-listener-address "192.168.2.201:$PORT201_202" \
  --gw-server-service-type NodePort

env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
  -u all_proxy -u ALL_PROXY \
  "$BUNDLE/bin/liqoctl" peer --kubeconfig "$K201" --remote-kubeconfig "$K203" \
  --remote-zenoh-listener-address "192.168.2.201:$PORT201_203" \
  --gw-server-service-type NodePort
```

**检查结果：** 两条命令均成功；201 出现两个 VirtualNode。201/202/203 无可用的 LoadBalancer 实现，因此显式选择 Gateway `NodePort`。API listener 使用 TCP NodePort，WireGuard Gateway 使用另一个 UDP NodePort；不要混用。

清除代理只作用于当前 peer 命令，用于防止 HTTP CONNECT 被发往 TLS API backend 而产生 `unexpected EOF`。若 kubeconfig 自身设置了 `proxy-url`，还需检查该项，不能只依赖环境变量。不要关闭 TLS 校验来绕过错误。

## 8. 验收：状态与真实协议

### 8.1 检查集群状态

```bash
for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" -n liqo get remoteapiaccesses
  kubectl --kubeconfig "$config" get connections.networking.liqo.io -A
  kubectl --kubeconfig "$config" get pods -A
 done
kubectl --kubeconfig "$K201" get virtualnodes -A
kubectl --kubeconfig "$K201" get nodes
"$BUNDLE/bin/liqoctl" info --kubeconfig "$K201"
```

**通过标准：** 四个 RemoteAPIAccess Ready；四条 Connection Connected；201 的两个 VirtualNode 对应 Node Ready；长驻 Liqo/bridge/Gateway Pod Ready。纯控制面包的 Gateway 为三个容器；额外安装 UDP adapter 后为五个，不能用三容器规则检查后者。

普通 `kubectl --kubeconfig "$K202" ...` 默认直连 202 API，只能证明管理访问可用，不能证明 Zenoh 通路正常。身份 Secret 的 `liqo.io/zenoh-controlplane-listener` 注解应指向对应集群内 listener Service，`liqo.io/zenoh-controlplane-required` 应为 `true`；检查时只输出注解，不输出 Secret data。

### 8.2 四方向协议验收（在仓库管理机执行）

若要复现 2026-10-13 的完整协议检查，管理机另需本仓库源码和 Go 1.25.5 工具链/依赖；离线前准备好工具链和模块缓存。先进入自己机器上的 Liqo 源码根目录（包含 `go.mod`），保留前文的 WORK、K201/K202/K203、ID 和端口变量。仅持有离线安装包时仍可完成安装和状态检查；不能把未运行的协议检查记为通过。

```bash
test -f go.mod
test -f docs/installation/results/2026-10-13-controlplane/controlplane-probe.go
GOTOOLCHAIN=go1.25.5 go build -o "$WORK/controlplane-probe" \
  ./docs/installation/results/2026-10-13-controlplane/controlplane-probe.go
export PORT202_201=$(kubectl --kubeconfig "$K202" -n liqo get service \
  "liqo-zenoh-api-listener-$ID201" -o jsonpath='{.spec.ports[0].nodePort}')
export PORT203_201=$(kubectl --kubeconfig "$K203" -n liqo get service \
  "liqo-zenoh-api-listener-$ID201" -o jsonpath='{.spec.ports[0].nodePort}')
"$WORK/controlplane-probe" "$K202" "192.168.2.201:$PORT201_202"
"$WORK/controlplane-probe" "$K201" "192.168.2.202:$PORT202_201"
"$WORK/controlplane-probe" "$K203" "192.168.2.201:$PORT201_203"
"$WORK/controlplane-probe" "$K201" "192.168.2.203:$PORT203_201"
```

**通过标准：** 每次输出的 `restCRUD`、`watchAdded`、`spdyExec`、`spdyPortForward`、`tlsVerification`、`tlsHostPreserved` 均为 `true`，`listenerTCPDials` 至少为 3，进程退出码为 0。探针会临时创建/删除 ConfigMap，在远端 proxy Pod 执行测试命令，并通过 port-forward 访问 controller-manager 的 `/healthz`。这些调用使用本仓库的 Zenoh dial/SPDY 实现；原 API Host 与证书校验保留。attach 未包含在该探针验收中。

2026-10-13 的三集群结果是历史验证记录；本次手册重写不会自动构成重新部署或新的现场验收。记录位置：仓库 `docs/installation/controlplane-201-202-203.md` 及 `docs/installation/results/2026-10-13-controlplane/`。

## 9. 常见故障定位

| 现象 | 优先检查与处理 |
| --- | --- |
| Helm 无法连接集群 | 核对本条命令的 KUBECONFIG，先用对应 kubectl 读取 `/readyz`；不要依赖隐式默认 context。 |
| ImagePullBackOff | 检查 Pod 所在物理节点的实际 CRI、`images.txt` 的完整标签及架构；在该节点补导镜像。 |
| bridge 启动报证书/路径错误 | 核对 Secret 文件名与 JSON5 中 `/etc/zenoh/...` 路径、router 地址和证书名称。 |
| RemoteAPIAccess 长期未 Ready | 查看该对象 describe、backend/listener 的 Pod 事件和日志；核对 ID、Secret 与调度情况。 |
| RemoteAPIAccess Ready，但 peer EOF | 核对 router 可达性/ACL、双方 backend、201 本地 listener 端口、环境代理及 kubeconfig 的 proxy-url。 |
| Gateway Service EXTERNAL-IP Pending | 本环境使用 `--gw-server-service-type NodePort` 重试 peer；查询实际 Gateway Service，不能拿 listener NodePort 代替。 |
| Connection 未 Connected | 检查 WireGuard UDP NodePort、节点间路由和防火墙；控制面可用不代表原生数据面可用。 |
| CRD apply 字段冲突 | 保留错误和现有 CRD，确认字段归属及版本；不要强制夺取字段或删除 CRD 后盲目重试。 |

例如排查 202 的 backend：

```bash
kubectl --kubeconfig "$K202" -n liqo describe remoteapiaccess remote-202-to-201
kubectl --kubeconfig "$K202" -n liqo get pods -o wide
kubectl --kubeconfig "$K202" -n liqo logs deployment/liqo-zenoh-api-backend --tail=100
kubectl --kubeconfig "$K202" -n liqo get events --sort-by=.lastTimestamp
```

历史单向资源消费拓扑下，provider 的 crd-replicator 曾输出 incoming consumer 的 `No reflector found`，但当时入向 ResourceSlice 复制和四方向协议检查通过。遇到同类日志须结合实际对象和协议结果判断，不把任意同名错误都当作已知无害问题。

## 10. 已有环境升级、重装和卸载

以下均为维护分支，**不属于新装必做步骤**。本节沿用前文的 BUNDLE、WORK、K201/K202/K203 变量；维护已有环境时，将它们指向本次实际安装包、私有工作目录和有效 kubeconfig。

### 10.1 原地更新同一 Zenoh 控制面包

先备份三个集群的 values、Zenoh Secret 和 RemoteAPIAccess。仅在目标包版本、CRD 兼容性和现有 values 已核对后执行第 6 节安装；沿用已有集群 ID 和 RemoteAPIAccess，不重复第 7.1 节，也不为已有 peering 反向增加资源消费关系。不要用新装示例覆盖现有自定义 values。

```bash
export BACKUP="$WORK/backup-$(date +%Y%m%d-%H%M%S)"
mkdir -m 700 "$BACKUP"
for node in 201 202 203; do
  config="$WORK/kubeconfigs/$node.yaml"
  helm --kubeconfig "$config" get values liqo -n liqo -a > "$BACKUP/values-$node.yaml"
  kubectl --kubeconfig "$config" -n liqo get secret zenoh-config -o json > "$BACKUP/zenoh-config-$node.json"
  kubectl --kubeconfig "$config" -n liqo get remoteapiaccesses -o yaml > "$BACKUP/remote-api-$node.yaml"
done
```

这不是 Kubernetes 全量备份。已有业务还需按其恢复要求备份数据、offloading 配置等。本小节只针对同一 `7f326d88` Zenoh 包的重试/配置维护；确认备份 values 适用于目标 Chart 后，逐集群把备份 values 作为安装脚本参数，例如 `KUBECONFIG="$K201" bash "$BUNDLE/scripts/install.sh" "$BACKUP/values-201.yaml"`，202/203 使用各自对应配置。跨版本升级不直接套用此命令。更新后重做第 8 节验收。Helm 回滚不等于回滚 CRD schema，也不保证控制器动态创建的对象同步恢复。

### 10.2 确需完整重装或卸载时

1. 先按 10.1 备份。若安装了 UDP adapter，先按其安装手册使用原 state 回滚插件，避免悬挂的网关模板引用和 addon Helm release。
2. 检查各集群 `kubectl --kubeconfig "$K201" get namespaceoffloadings -A`（202/203 换用对应 kubeconfig），先按业务要求取消 offloading、确认工作负载和数据已迁回。执行 unpeer 前，用第 3 节的 `/readyz` 检查确认管理机仍能直连两端管理员 API：本版本 unpeer 没有 `--remote-zenoh-listener-address` 参数。再由 consumer 解除全部 peering。下面只覆盖本文的两条；其他 consumer/反向 peering 也需处理。

```bash
"$BUNDLE/bin/liqoctl" unpeer --kubeconfig "$K201" --remote-kubeconfig "$K202" --skip-confirm --timeout 3m
"$BUNDLE/bin/liqoctl" unpeer --kubeconfig "$K201" --remote-kubeconfig "$K203" --skip-confirm --timeout 3m
```

3. 在三个集群逐个卸载；`--purge` 会清理 Liqo CRD 及其自定义资源，执行前必须完成前述业务迁移。

```bash
for config in "$K201" "$K202" "$K203"; do
  "$BUNDLE/bin/liqoctl" uninstall --kubeconfig "$config" --purge --skip-confirm --timeout 3m
 done
```

4. 检查 CRD、租户 namespace、虚拟 Node、集群级 RBAC、webhook、RuntimeClass 残留，按对象实际归属逐个处理。保留外部 `zenoh-system` 和业务 namespace；不要按 `liqo*` 前缀批量删除，也不要默认强制移除 finalizer。历史环境曾残留指向已删除租户 namespace 的 ClusterRoleBinding，需要单独审计。
5. 若重装，重新创建 `liqo` namespace，恢复原 Zenoh Secret 后执行第 6～8 节；旧 Cluster ID 和旧 NodePort 不继续使用。恢复 Secret 只保留 name、namespace、type、data，不携带旧 UID、resourceVersion、ownerReferences、managedFields。

下面按节点 201 演示恢复，202/203 分别替换文件和 kubeconfig 后执行：

```bash
python3 - "$BACKUP/zenoh-config-201.json" > "$BACKUP/restore-201.json" <<'PY'
import json, sys
with open(sys.argv[1]) as stream:
    old = json.load(stream)
json.dump({"apiVersion": "v1", "kind": "Secret",
           "metadata": {"name": "zenoh-config", "namespace": "liqo"},
           "type": old.get("type", "Opaque"), "data": old["data"]}, sys.stdout)
PY
kubectl --kubeconfig "$K201" create namespace liqo --dry-run=client -o yaml | \
  kubectl --kubeconfig "$K201" apply -f -
kubectl --kubeconfig "$K201" apply --server-side --field-manager=liqo-zenoh-bootstrap \
  -f "$BACKUP/restore-201.json"
```

### 10.3 回退到 direct 或旧版本的边界

不要仅将 `controlPlane.transport` 改为 `direct`，就假定现有身份 Secret 上的 Zenoh listener/required 注解会自动消失。当前源码只在 Zenoh 模式下添加这些标记，没有完整的自动移除流程。

本手册不把这种原地切换列为已验证回滚方案。需要回退时，应先验证远端 API 直连，按目标版本制定维护流程：解除 peering、按目标版本重建认证/传输配置、重新建立关系并做协议验收。历史 2026-10-13 记录验证了本包重装，未验证 direct 原地切换或跨版本降级。单独 `helm uninstall` 也不能替代上述 Liqo 卸载流程，且不会自动删除单独 apply 的 CRD。
