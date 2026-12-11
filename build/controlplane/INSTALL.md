# Liqo 基于 Zenoh 的控制面传输：完整使用流程

更新时间：2026-11-26。适用范围：包含 `6f94b709` 控制面传输功能、Fabric ping Chart 修复及后续证书同步修复的当前源码。镜像、Chart、CRD 和 `liqoctl` 应来自同一次构建。旧离线归档不会因源码修改而自动更新。

本文以三个独立 Kubernetes/K3s 集群为例：201 消费 202、203 的资源。管理机执行所有命令；只有 `ssh` 内的命令在节点执行。按章节顺序，在同一 Bash 会话中操作。已有 Liqo、RAA 或 UDP adapter 的环境先阅读第 13 节，复用有效配置和既有资源。

## 1. 先理解访问路径和操作顺序

整体顺序为：

```text
准备互通的 Zenoh router 网络和客户端凭据
  → 构建/校验安装包并导入镜像
  → 三个集群创建 Zenoh Secret、安装 Liqo 并启用 zenoh 模式
  → 读取实际 ClusterID 并配置 router ACL
  → 创建四个方向的 RemoteAPIAccess（RAA）
  → 从 201 发起两条 peering
  → 验证真实 API 请求、资源卸载和流式操作
  → 按需安装数据面 UDP adapter
```

以 201 访问 202 为例：

```text
201 的 Virtual Kubelet / CRD Replicator / Controller
  → 201 中目标为 202 的 listener Service:8443
  → 201 的 Zenoh bridge listener
  → Zenoh 网络
  → 202 的 Zenoh bridge backend
  → 202 的 kubernetes Service:443
```

管理机上的 `liqoctl` 通过 `201节点IP:listener-TCP-NodePort` 进入同一 listener。远端 kubeconfig 的 `server` 保持 202 原来的 API 地址，客户端只更换 TCP 拨号目标，保留原 TLS 校验、HTTP Host 和 Kubernetes 凭据。

三种对象的作用不同：

| 对象 | 作用 |
| --- | --- |
| Zenoh router / broker | 承载 bridge 间的 Zenoh 通信，独立于 Liqo Chart 部署 |
| RemoteAPIAccess，简称 RAA | 声明本地到某个远端 API 的通路，控制器据此维护 listener、Service 和共享 backend |
| peering | 建立单向资源消费关系、认证、网络以及资源申请 |

201→202、201→203 两条 peering 对应 201↔202、201↔203 四个方向的 RAA。双向 API 通路不会自动建立反向资源消费关系。

本功能首先改变控制面 API 传输。应用 Pod 网络仍使用原生 WireGuard/GENEVE/Fabric；需要把 WireGuard 外层 UDP 也交给 Zenoh 时，再执行第 12 节的独立 UDP adapter 流程。

## 2. 环境、router 和镜像前置条件

### 2.1 示例拓扑

| 集群 | 角色 | Pod CIDR | Service CIDR | 本地 router 入口示例 |
| --- | --- | --- | --- | --- |
| 192.168.2.201 | consumer | 10.42.0.0/16 | 10.43.0.0/16 | tls/192.168.2.201:7447 |
| 192.168.2.202 | provider | 10.44.0.0/16 | 10.45.0.0/16 | tls/192.168.2.202:7447 |
| 192.168.2.203 | provider | 10.46.0.0/16 | 10.47.0.0/16 | tls/192.168.2.203:7447 |

地址和 CIDR 是示例，安装前核对实际集群。三个集群之间，以及 Pod/Service 网段、物理网络和保留网段之间不得冲突。本文不修改 K3s/CNI 的网段。

可在三个集群各部署一个 router，并使三个 router 互联；也可以使用其他已经验证互通的拓扑。每个 bridge 连接本地 router 时，仍然要求 router 网络能够把连接送达目标 backend。三个互不连通的 router 无法提供跨集群 API 通路。

router 的镜像、部署清单、服务端证书和 ACL 由环境维护，控制面安装包不安装 router。部署 router 时需要：

- 在 bridge 所在节点/Pod 与 router 之间，以及 router 之间放通实际使用的 TCP/TLS 端口。
- 提供匹配连接 DNS 名/IP SAN 的 router 服务端证书。
- 使用 mTLS 时，为各集群 bridge 准备客户端证书/私钥；router 信任相应 CA，并允许其身份。
- 放行 bridge 使用的服务发现、发布、订阅和请求/响应消息。按 ClusterID 限制 key 时，在第 7 节获取实际 ID 后更新 ACL。
- 使用与实际 Zenoh/bridge 版本匹配的配置格式和命名空间。单纯 TCP 7447 可达不足以证明 Zenoh 协议和 ACL 正常。

### 2.2 工具与网络

管理机需要 Bash、Python 3/PyYAML、kubectl、Helm 3、tar、gzip、sha256sum。示例从 K3s 节点取 kubeconfig、导入镜像，额外使用 SSH/SCP；源码构建和第 10 节的源码探针需要 Go 1.25.5。

原生数据面需要 WireGuard UDP Service 可达；listener 使用另外的 TCP Service。API Server 到本地 Virtual Kubelet 的 HTTPS 请求也必须符合现有集群网络和认证要求。

Virtual Kubelet 会读取本地 `kube-system/extension-apiserver-authentication` ConfigMap 的 `client-ca-file`，并使用客户端证书及 webhook 认证/授权。该 CA 必须可用，相应 ServiceAccount 需要读取/监听权限；它是 API Server 调用 Virtual Kubelet 时的客户端认证 CA，与 Zenoh router CA 分开维护。

所有可能调度 controller-manager、Virtual Kubelet、CRD Replicator、Gateway 和 bridge 的节点，都需要能够拉取镜像或已在实际 Kubernetes CRI 中导入镜像。只在管理机 Docker 中加载镜像不等于完成节点导入。

## 3. 源码检查、Fabric ping 修复与构建

### 3.1 原始 Chart 的问题与修复范围

原始 `6f94b709` 给 Fabric DaemonSet 添加了 `--ping-*`，同时引用默认 values 中不存在的 `networking.fabric.config.ping`。这会造成 Helm 空值渲染错误；仅补齐 values 后，Fabric 二进制仍不接受这些 Gateway 参数。

修复后的行为是：

- Fabric 不接收 `--ping-*`。
- WireGuard Gateway Client/Server 的 `gateway` 容器接收 ping 参数。
- 丢包阈值、间隔和状态更新周期来自 `networking.gatewayTemplates.ping`。
- 打包工具直接使用修复后的源 Chart，不再临时删除 Fabric 模板中的参数。

源码根目录可执行以下静态检查，无需连接 Kubernetes：

```bash
helm lint ./deployments/liqo --with-subcharts --set tag=local-check
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s test/helm -p 'test_*.py' -v
```

`--set tag=local-check` 用于提供源 Chart 必需的镜像版本；默认传输仍是 `direct`。回归测试还检查 `zenoh` 模式，以及自定义 ping 配置是否同时作用于 Client/Server。

### 3.2 构建离线安装包

已经持有目标版本安装包时跳过本节，进入第 4 节。构建机需要 Docker、Helm、Git、Python 3/PyYAML、Go 及可用的模块/基础镜像/APK 依赖。离线安装不代表构建阶段也完全离线。

先提供兼容的 `zenoh-bridge-tcp` 本地镜像。构建工具会复用它，不会构建 router 或 bridge 本体。至少核对以下参数存在：

```bash
export BRIDGE_IMAGE=liqo-zenoh-bridge-tcp:compat-1.10
docker image inspect "$BRIDGE_IMAGE" --format '{{.Os}}/{{.Architecture}}'
docker run --rm --network none "$BRIDGE_IMAGE" --version
docker run --rm --network none "$BRIDGE_IMAGE" --help
```

帮助应支持 `--listen`、`--backend`、`--zenoh-config`、`--reliability`、`--metrics-addr`，且实现 raw TCP、stream 模式。镜像平台应匹配目标节点。

正式构建前应先提交要发布的修复；当前脚本使用 HEAD 短 SHA 作为镜像标签的一部分。相同 HEAD 下反复构建不同的未提交代码会复用标签，可能遇到节点缓存旧镜像。

在源码根目录执行：

```bash
export SOURCE_ROOT="$PWD"
git diff --exit-code
git diff --cached --exit-code
export SOURCE_REV=$(git rev-parse --short=8 HEAD)
export BUILD_DIR="$SOURCE_ROOT/dist/controlplane/$SOURCE_REV"
python3 build/controlplane/package.py \
  --output "$BUILD_DIR" --arch amd64 --bridge-image "$BRIDGE_IMAGE"
export PACKAGE_NAME="liqo-zenoh-controlplane-$SOURCE_REV-linux-amd64"
```

生成三个发布文件：

```text
<PACKAGE_NAME>-installer.tar.gz
<PACKAGE_NAME>-images.tar.gz
<PACKAGE_NAME>-SHA256SUMS
```

installer 包含 Chart、CRD、改造版 `liqoctl`、脚本、示例和说明；images 包含 Liqo 及 bridge 运行镜像。`manifest.json` 记录源提交、构建时的跟踪文件差异、工具链、镜像 ID 和二进制摘要。构建不会推送镜像，也不会访问/修改 Kubernetes。

## 4. 校验安装包，建立私有工作目录

以下步骤在安装管理机执行。将 `PACKAGE_DIR`、`PACKAGE_NAME` 改为实际发布文件的位置和名称，包名中的 SHA 取自本次构建，不能照搬历史版本：

```bash
export PACKAGE_DIR=/absolute/path/to/release-files
export PACKAGE_NAME=liqo-zenoh-controlplane-YOUR_COMMIT-linux-amd64
export WORK="$HOME/liqo-zenoh-install-$(date -u +%Y%m%dT%H%M%SZ)"
umask 077
mkdir -p "$WORK/package" "$WORK/kubeconfigs" "$WORK/tls" \
  "$WORK/values" "$WORK/remote-api" "$WORK/backup" "$WORK/logs"
chmod 700 "$WORK"
(cd "$PACKAGE_DIR" && sha256sum -c "$PACKAGE_NAME-SHA256SUMS")
tar -xzf "$PACKAGE_DIR/$PACKAGE_NAME-installer.tar.gz" -C "$WORK/package"
export BUNDLE="$WORK/package/$PACKAGE_NAME"
(cd "$BUNDLE" && sha256sum -c SHA256SUMS)
export LIQOCTL="$BUNDLE/bin/liqoctl"
"$LIQOCTL" peer --help
```

帮助中必须包含 `--remote-zenoh-listener-address`。保留 WORK 的路径以便后续维护；其中将保存 kubeconfig、私钥、备份和运行记录，不加入 Git、不放入公共安装包。

定义仅对指定命令关闭环境代理的函数：

```bash
without_proxy() {
  env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
    -u all_proxy -u ALL_PROXY "$@"
}
```

若 kubeconfig 自身包含 `proxy-url`，仍需单独处理；上述函数只移除环境变量代理。listener 是 raw TCP 入口，不应把 HTTP CONNECT 当作 Kubernetes TLS 数据发送给它。

## 5. 准备 kubeconfig 和节点镜像

### 5.1 管理员 kubeconfig

已有可用配置时，将三个管理员 kubeconfig 安全保存为 `$WORK/kubeconfigs/201.yaml`、`202.yaml`、`203.yaml`，权限 0600。新装 K3s 示例可执行下面的获取方式；该循环会写入这些文件，只在新建工作目录使用：

```bash
for node in 201 202 203; do
  ssh root@192.168.2.$node 'cat /etc/rancher/k3s/k3s.yaml' \
    > "$WORK/kubeconfigs/$node.yaml"
  sed -i "s/127.0.0.1:6443/192.168.2.$node:6443/" "$WORK/kubeconfigs/$node.yaml"
  chmod 600 "$WORK/kubeconfigs/$node.yaml"
done
export K201="$WORK/kubeconfigs/201.yaml"
export K202="$WORK/kubeconfigs/202.yaml"
export K203="$WORK/kubeconfigs/203.yaml"
for config in "$K201" "$K202" "$K203"; do
  without_proxy kubectl --kubeconfig "$config" get --raw=/readyz
  without_proxy kubectl --kubeconfig "$config" get nodes -o wide
  helm --kubeconfig "$config" list -A
done
```

每个 API 应返回 `ok`，物理节点 Ready，API TLS 校验正常。新装环境不应残留旧 Liqo release/资源；已有安装转第 13 节。API 地址替换必须匹配证书 SAN，不通过关闭 TLS 校验绕过错误。

### 5.2 导入所有目标节点

单节点 K3s 示例：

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

多节点集群对所有可调度节点重复导入。普通 containerd 使用脚本模式 `containerd`，Docker 使用 `docker`，以 Kubernetes 的实际运行时为准。应包含 `images.txt` 的全部完整镜像名和标签。

## 6. 创建 Zenoh Secret，启用传输模式并安装 Liqo

### 6.1 每个集群独立配置和凭据

复制示例：

```bash
for node in 201 202 203; do
  mkdir -p "$WORK/tls/$node"
  cp "$BUNDLE/examples/zenoh-config.json5" "$WORK/tls/$node/config.json5"
done
```

编辑每个 JSON5 的 router 入口，分别连接该集群实际可达的 router。使用本文本地 router 拓扑时，201 配置的核心内容如下，202/203 替换为对应地址及自己的客户端凭据：

```json5
{
  mode: "client",
  connect: {
    endpoints: ["tls/192.168.2.201:7447"],
    timeout_ms: -1,
    exit_on_failure: false,
    retry: {
      period_init_ms: 1000,
      period_max_ms: 4000,
      period_increase_factor: 2.0,
    },
  },
  scouting: { multicast: { enabled: false } },
  transport: {
    link: {
      tls: {
        enable_mtls: true,
        root_ca_certificate: "/etc/zenoh/ca.crt",
        connect_certificate: "/etc/zenoh/tls.crt",
        connect_private_key: "/etc/zenoh/tls.key",
        verify_name_on_connect: true,
      },
    },
  },
}
```

在每个目录放入相应 `ca.crt`、`tls.crt`、`tls.key`。这些文件由证书签发/运维流程提供；Liqo 不自动签发 router 客户端证书。每个目录包含：

```text
tls/<node>/config.json5
tls/<node>/ca.crt
tls/<node>/tls.crt
tls/<node>/tls.key
```

控制器从源 Secret 生成 `liqo/liqo-zenoh-api-config` 运行 Secret，复制配置和 TLS 文件，由 Listener/Backend 挂载到 `/etc/zenoh/`。源 Secret 不会被改写；`liqo-zenoh-api-config` 是控制器保留名称，不能用作源 Secret。旧环境若使用 `ca.pem/cert.pem/key.pem`，保持原文件键及 JSON5 引用一致即可，控制器没有强制 `.crt` 文件名；UDP adapter 的 prepare 另有键名要求，见第 12 节。

Listener/Backend 通过 `--zenoh-config /etc/zenoh/config.json5` 读取重试参数，bridge 没有独立的 `--retry` 命令行选项。控制器仅补齐未提供或为 `null` 的 `connect.timeout_ms=-1`、`exit_on_failure=false` 和 `retry` 的 1000/4000/2 默认值；显式设置的值及 endpoint 内的参数仍保留。运行配置发生变化时，配置摘要会触发两个 Deployment 滚动更新。解析失败时保留上次有效运行配置；默认重试用于 bridge 到 Router 的建连，不能保证活动 API 流无中断。

Liqo 到 Listener 的 `rest.Config.Dial` 还提供有限的 TCP 建连重试：每次拨号最长 3 秒，总预算 10 秒；退避从 250 毫秒开始翻倍，最大 2 秒，并遵守调用方更短的 deadline 和取消。只重试连接拒绝、超时、临时 DNS 错误等网络故障，连接一旦建立就交给原 API 传输处理。原远端 API 的 Host、TLS 校验及凭据保留，不会切回远端直连，也不会在此层重放写请求或恢复 exec 会话。VK/CRD Replicator 的 informer 负责 list/watch 重建，工作队列继续负责资源同步失败后的退避重试。Listener 已接受 TCP 但后面的 Router/Backend/API 卡住时，拨号重试不生效，需要 API 请求超时、Zenoh 重连和端到端健康检查配合。

只对尚无源 Secret 的集群执行：

```bash
for node in 201 202 203; do
  config="$WORK/kubeconfigs/$node.yaml"
  kubectl --kubeconfig "$config" create namespace liqo --dry-run=client -o yaml | \
    kubectl --kubeconfig "$config" apply -f -
  kubectl --kubeconfig "$config" -n liqo create secret generic zenoh-config \
    --from-file=config.json5="$WORK/tls/$node/config.json5" \
    --from-file=ca.crt="$WORK/tls/$node/ca.crt" \
    --from-file=tls.crt="$WORK/tls/$node/tls.crt" \
    --from-file=tls.key="$WORK/tls/$node/tls.key"
done
```

### 6.2 核对 Helm values

```bash
for node in 201 202 203; do
  cp "$BUNDLE/examples/values-$node.yaml" "$WORK/values/$node.yaml"
done
```

核对各集群 `apiServer.address`、`ipam.podCIDRs`、`ipam.serviceCIDR`、`ipam.reservedSubnets`。示例保留物理网段 `192.168.2.0/24`，根据环境补充其他保留网段。

新控制面包的 Chart 已预设以下配置；自备 Chart 或旧 values 则必须显式核对这些字段：

```yaml
controlPlane:
  transport: zenoh
  zenoh:
    bridgeImage: YOUR_COMPATIBLE_BRIDGE_IMAGE
    configSecretName: zenoh-config
    configSecretKey: config.json5
```

其中镜像字段使用本次 `images.txt` 中的真实 bridge 引用，不能把上述占位值用于安装。源 Chart 默认 `direct`；仅创建 RAA 不会自动开启控制器。controller-manager、Virtual Kubelet、CRD Replicator 和 `liqoctl` 都需包含本功能，单独替换 controller-manager 无法给旧组件补齐 Dialer/SPDY 路径。

### 6.3 安装和检查

```bash
without_proxy env KUBECONFIG="$K201" bash "$BUNDLE/scripts/install.sh" "$WORK/values/201.yaml"
without_proxy env KUBECONFIG="$K202" bash "$BUNDLE/scripts/install.sh" "$WORK/values/202.yaml"
without_proxy env KUBECONFIG="$K203" bash "$BUNDLE/scripts/install.sh" "$WORK/values/203.yaml"
for config in "$K201" "$K202" "$K203"; do
  helm --kubeconfig "$config" status liqo -n liqo
  kubectl --kubeconfig "$config" -n liqo get pods
  kubectl --kubeconfig "$config" wait --for=condition=Established \
    crd/remoteapiaccesses.core.liqo.io --timeout=120s
done
```

安装脚本依次检查源 Secret、渲染 Chart、server-side apply CRD、等待 Established，再执行 `helm upgrade --install --skip-crds --wait`。普通 Helm upgrade 不自动更新 `crds/` 中的已存在 schema，所以脚本独立管理 CRD。脚本不创建 router、Secret、RAA 或 peering。

预期 release 为 `deployed`，常驻 Pod Ready。此时没有 RAA，尚未创建 backend/listener 属于正常现象。任一安装失败先处理该错误；Helm `--wait` 不代表安装失败后已自动回滚。

## 7. 获取实际 ClusterID，建立四条 RAA

```bash
export ID201=$(kubectl --kubeconfig "$K201" -n liqo get cm liqo-clusterid-configmap -o jsonpath='{.data.CLUSTER_ID}')
export ID202=$(kubectl --kubeconfig "$K202" -n liqo get cm liqo-clusterid-configmap -o jsonpath='{.data.CLUSTER_ID}')
export ID203=$(kubectl --kubeconfig "$K203" -n liqo get cm liqo-clusterid-configmap -o jsonpath='{.data.CLUSTER_ID}')
printf '201=%s\n202=%s\n203=%s\n' "$ID201" "$ID202" "$ID203"
```

三个 ID 必须非空且不同。重装可能改变 ID，始终使用当前查询值。根据这些值完成 router ACL 放行。

RAA 是 `core.liqo.io/v1beta1` 的 namespace 级资源，当前控制器要求它位于 Liqo namespace。`spec.remoteClusterID` 填对方的 ClusterID，创建后不可修改。以下函数仅用于新装；已有同目标 RAA 时复用原对象，不重复创建第二个控制同名 listener 的对象：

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
  kubectl --kubeconfig "$config" -n liqo wait raa --all \
    --for=condition=Ready --timeout=5m
  kubectl --kubeconfig "$config" -n liqo get raa,deployments,services
done
```

预期对象：

| 集群 | RAA/listener 数 | backend 数 |
| --- | --- | --- |
| 201 | 2，目标分别为 202、203 | 1，共享 |
| 202 | 1，目标为 201 | 1 |
| 203 | 1，目标为 201 | 1 |

双方创建 RAA，才能启动各自 backend/listener。`peer` 不会自动代建 RAA。listener Deployment/Service 归对应 RAA 所有，删除 RAA 会触发它们的回收；共享 backend 没有绑定到某个 RAA，不会随最后一个 RAA 自动删除。

RAA Ready 当前依据本地 Deployment 的 `AvailableReplicas` 和 NodePort 已分配判断，没有跨 Zenoh 的远端连通性探测。继续进行第 8～11 节验证。

## 8. 查询本地 listener，建立两条 peering

### 8.1 查询每个方向的入口

```bash
export PORT201_202=$(kubectl --kubeconfig "$K201" -n liqo get service \
  "liqo-zenoh-api-listener-$ID202" -o jsonpath='{.spec.ports[0].nodePort}')
export PORT201_203=$(kubectl --kubeconfig "$K201" -n liqo get service \
  "liqo-zenoh-api-listener-$ID203" -o jsonpath='{.spec.ports[0].nodePort}')
export PORT202_201=$(kubectl --kubeconfig "$K202" -n liqo get service \
  "liqo-zenoh-api-listener-$ID201" -o jsonpath='{.spec.ports[0].nodePort}')
export PORT203_201=$(kubectl --kubeconfig "$K203" -n liqo get service \
  "liqo-zenoh-api-listener-$ID201" -o jsonpath='{.spec.ports[0].nodePort}')
```

NodePort 取自本次 Service，不能照抄旧记录。管理机连接规则：

| API 方向 | 远端 kubeconfig | listener 地址 |
| --- | --- | --- |
| 201→202 | K202 | 192.168.2.201:$PORT201_202 |
| 201→203 | K203 | 192.168.2.201:$PORT201_203 |
| 202→201 | K201 | 192.168.2.202:$PORT202_201 |
| 203→201 | K201 | 192.168.2.203:$PORT203_201 |

集群内组件使用 RAA 状态里的 `liqo-zenoh-api-listener-<远端ID>.liqo.svc:8443`。外部 CLI 使用上表 NodePort。`--remote-zenoh-listener-address` 始终指向发起集群中通往目标的 listener。

### 8.2 建立资源消费关系

```bash
without_proxy "$LIQOCTL" peer \
  --kubeconfig "$K201" --remote-kubeconfig "$K202" \
  --remote-zenoh-listener-address "192.168.2.201:$PORT201_202" \
  --gw-server-service-type NodePort
without_proxy "$LIQOCTL" peer \
  --kubeconfig "$K201" --remote-kubeconfig "$K203" \
  --remote-zenoh-listener-address "192.168.2.201:$PORT201_203" \
  --gw-server-service-type NodePort
```

`peer` 包含网络、认证和资源申请/VirtualNode 创建，通常无需先单独 `authenticate`。默认请求资源可按 provider 能力调整；需要显式约束时查看本次 CLI 的 `peer --help` 中 CPU、memory、pods 选项。

本示例没有 LoadBalancer 实现，因此 Gateway 使用 NodePort。API listener 是 TCP NodePort，WireGuard Gateway 是另一个 UDP NodePort，两者用途和端口都不同。

只建立认证时可单独使用以下命令；它不等于完整 peering：

```bash
without_proxy "$LIQOCTL" authenticate \
  --kubeconfig "$K201" --remote-kubeconfig "$K202" \
  --remote-zenoh-listener-address "192.168.2.201:$PORT201_202"
```

远端 kubeconfig 的 `server` 仍保持原 API 地址，不改为 listener 地址，不关闭 TLS 验证。自定义 Dialer 会把实际 TCP 目的地改为 listener。

## 9. 状态与身份配置检查

```bash
for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" -n liqo get raa
  kubectl --kubeconfig "$config" get connections.networking.liqo.io -A
  kubectl --kubeconfig "$config" get pods -A
done
kubectl --kubeconfig "$K201" get virtualnodes -A
kubectl --kubeconfig "$K201" get nodes -L liqo.io/remote-cluster-id
"$LIQOCTL" info --kubeconfig "$K201"
```

预期四条 Connection Connected、201 的两个虚拟节点 Ready、常驻 Pod Ready。纯控制面包的原生 Gateway 为三个容器；安装 UDP adapter 后为五个。

只输出身份 Secret 的名称和传输注解，不输出 Data 或整个 metadata；`last-applied-configuration` 也可能包含凭据：

```bash
for config in "$K201" "$K202" "$K203"; do
  kubectl --kubeconfig "$config" get secrets -A \
    -l liqo.io/remote-cluster-id \
    -o go-template='{{range .items}}{{.metadata.namespace}}/{{.metadata.name}} listener={{index .metadata.annotations "liqo.io/zenoh-controlplane-listener"}} required={{index .metadata.annotations "liqo.io/zenoh-controlplane-required"}}{{"\n"}}{{end}}'
done
```

对应 kubeconfig 身份 Secret 应带本地 listener 地址，并在要求 Zenoh 时带 `required=true`。`required=true` 但 listener 缺失会使客户端构造报错，避免初始化阶段回落到直连。

## 10. 四方向真实 API 验收

普通 `kubectl --kubeconfig "$K202"` 直接访问 202 API，不能证明请求经过 Zenoh。本节提供完整的只读探针源码，不依赖历史结果目录或另行下载的探针。

在包含 `go.mod` 的 Liqo 源码根目录执行；管理机需准备 Go 1.25.5 及模块依赖。探针保留原 Host/TLS 校验，强制禁用代理，读取目标集群的版本和真实 ClusterID，并确认自定义 Dialer 被使用。它不创建或修改资源。

```bash
cat > "$WORK/zenoh-api-check.go" <<'GO'
package main

import (
    "context"
    "encoding/json"
    "fmt"
    "net"
    "net/http"
    "net/url"
    "os"
    "sync/atomic"
    "time"

    zenoh "github.com/liqotech/liqo/pkg/controlplane/zenoh"
    metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
    "k8s.io/client-go/kubernetes"
    "k8s.io/client-go/tools/clientcmd"
)

func run() error {
    if len(os.Args) != 3 {
        return fmt.Errorf("usage: zenoh-api-check remote-kubeconfig local-listener-host:port")
    }
    cfg, err := clientcmd.BuildConfigFromFlags("", os.Args[1])
    if err != nil {
        return err
    }
    if cfg.Insecure {
        return fmt.Errorf("kubeconfig disables TLS verification")
    }
    originalHost := cfg.Host
    if err = zenoh.ConfigureDialerForAddress(cfg, os.Args[2]); err != nil {
        return err
    }
    cfg.Proxy = func(*http.Request) (*url.URL, error) { return nil, nil }
    cfg.Timeout = 10 * time.Second
    dial := cfg.Dial
    var dials atomic.Uint64
    cfg.Dial = func(ctx context.Context, network, address string) (net.Conn, error) {
        dials.Add(1)
        return dial(ctx, network, address)
    }
    client, err := kubernetes.NewForConfig(cfg)
    if err != nil {
        return err
    }
    version, err := client.Discovery().ServerVersion()
    if err != nil {
        return err
    }
    cm, err := client.CoreV1().ConfigMaps("liqo").Get(context.Background(), "liqo-clusterid-configmap", metav1.GetOptions{})
    if err != nil {
        return err
    }
    if cfg.Host != originalHost || dials.Load() == 0 || cm.Data["CLUSTER_ID"] == "" {
        return fmt.Errorf("host, dialer or cluster identity check failed")
    }
    return json.NewEncoder(os.Stdout).Encode(map[string]any{
        "remoteAPIHost": cfg.Host, "listener": os.Args[2],
        "clusterID": cm.Data["CLUSTER_ID"], "serverVersion": version.GitVersion,
        "listenerTCPDials": dials.Load(), "tlsVerification": !cfg.Insecure,
    })
}

func main() {
    if err := run(); err != nil {
        fmt.Fprintln(os.Stderr, err)
        os.Exit(1)
    }
}
GO
GOTOOLCHAIN=go1.25.5 go build -o "$WORK/zenoh-api-check" "$WORK/zenoh-api-check.go"
"$WORK/zenoh-api-check" "$K202" "192.168.2.201:$PORT201_202"
"$WORK/zenoh-api-check" "$K201" "192.168.2.202:$PORT202_201"
"$WORK/zenoh-api-check" "$K203" "192.168.2.201:$PORT201_203"
"$WORK/zenoh-api-check" "$K201" "192.168.2.203:$PORT203_201"
```

依次返回的 ClusterID 应为 ID202、ID201、ID203、ID201，`tlsVerification=true`，`listenerTCPDials` 至少为 1，且命令退出码为 0。该探针验证 REST、TLS 和真实路由；watch、exec、attach、port-forward 继续按第 11 节分别验收。

## 11. 资源卸载、watch、日志和流式操作

### 11.1 创建专用测试 namespace 和两个远端工作负载

```bash
export DEMO_NS=zenoh-controlplane-check
kubectl --kubeconfig "$K201" create namespace "$DEMO_NS"
"$LIQOCTL" offload namespace "$DEMO_NS" --kubeconfig "$K201" \
  --pod-offloading-strategy Remote
export DEMO_IMAGE=busybox:1.36
```

如果 namespace 已存在，先确认归属，再选用新的专用名称。`DEMO_IMAGE` 应替换为两端实际可拉取或预先导入、且提供 `sh` 和 `httpd` 的镜像；离线 Liqo 包不包含该业务镜像。

以下两个 Deployment 通过虚拟节点上的 `liqo.io/remote-cluster-id` 标签分别调度到 202、203：

```bash
create_demo() {
  local node="$1" remote_id="$2"
  cat > "$WORK/values/demo-$node.yaml" <<YAML
apiVersion: apps/v1
kind: Deployment
metadata:
  name: zenoh-check-$node
  namespace: $DEMO_NS
spec:
  replicas: 1
  selector:
    matchLabels:
      app: zenoh-check-$node
  template:
    metadata:
      labels:
        app: zenoh-check-$node
    spec:
      nodeSelector:
        liqo.io/remote-cluster-id: "$remote_id"
      containers:
      - name: http
        image: $DEMO_IMAGE
        command: ["sh", "-c"]
        args: ["mkdir -p /tmp/www; echo provider-$node > /tmp/www/index.html; echo provider-$node-ready; exec httpd -f -p 8080 -h /tmp/www"]
        ports:
        - containerPort: 8080
        resources:
          requests:
            cpu: 10m
            memory: 16Mi
YAML
  kubectl --kubeconfig "$K201" apply -f "$WORK/values/demo-$node.yaml"
  kubectl --kubeconfig "$K201" -n "$DEMO_NS" rollout status \
    "deployment/zenoh-check-$node" --timeout=180s
}
create_demo 202 "$ID202"
create_demo 203 "$ID203"
kubectl --kubeconfig "$K201" -n "$DEMO_NS" get pods -o wide
```

确认两个 Pod 分别运行在对应虚拟节点上。在 provider 可查看 `shadowpods -A` 及实际 Pod；远端 namespace 默认可能有映射后缀，不根据本地 namespace 名猜测远端路径。

### 11.2 验证 watch、日志和 exec

另一个终端以同一 K201、DEMO_NS 值运行 watch，观察创建、重建和 Ready 状态同步；结束时 Ctrl-C：

```bash
kubectl --kubeconfig "$K201" -n "$DEMO_NS" get pods -w
```

在原终端执行：

```bash
for node in 202 203; do
  kubectl --kubeconfig "$K201" -n "$DEMO_NS" logs "deployment/zenoh-check-$node"
  kubectl --kubeconfig "$K201" -n "$DEMO_NS" exec "deployment/zenoh-check-$node" \
    -- sh -c 'cat /tmp/www/index.html'
done
```

日志/exec 分别应包含 provider-202、provider-203。对这些远端 Pod 的操作会经过本地 API、Virtual Kubelet，再由 Virtual Kubelet 使用远端 REST/SPDY 配置访问 provider。

### 11.3 验证 port-forward

在保持变量的终端执行：

```bash
kubectl --kubeconfig "$K201" -n "$DEMO_NS" port-forward \
  deployment/zenoh-check-202 18080:8080 --address 127.0.0.1
```

另开终端访问，预期响应为 `provider-202`，之后停止 port-forward：

```bash
curl --noproxy '*' --fail http://127.0.0.1:18080/
```

再对 203 重复，可使用本地端口 18081。

### 11.4 SPDY 与 WebSocket 的边界

该提交给远端 exec/attach/port-forward 实现了遵循自定义 Dialer 的 SPDY transport，没有新增 WebSocket executor/fallback。Kubernetes/kubectl 版本变化可能影响入口协议，需记录客户端、API Server、Virtual Kubelet 的组合并实际验证。

当所用 kubectl 支持相应开关时，可用下列方式单独诊断 SPDY 路径；这不等于已经验证 WebSocket：

```bash
KUBECTL_REMOTE_COMMAND_WEBSOCKETS=false kubectl --kubeconfig "$K201" \
  -n "$DEMO_NS" exec deployment/zenoh-check-202 -- cat /tmp/www/index.html
KUBECTL_PORT_FORWARD_WEBSOCKETS=false kubectl --kubeconfig "$K201" \
  -n "$DEMO_NS" port-forward deployment/zenoh-check-202 18080:8080 --address 127.0.0.1
```

attach 可对自行准备、启用 stdin/TTY 的远端测试容器验证；本文 HTTP 容器不要求交互输入，不将其列为 attach 验收用例。控制面验收至少记录四方向 REST、Pod 创建/状态同步、watch、logs、exec、port-forward，并分别记录其结果，不能仅以 RAA Ready 代替。

## 12. 可选：应用数据面也通过 Zenoh

控制面正常后，若需要把 WireGuard 外层 UDP 也交给 Zenoh，使用 `build/udp-adapter/INSTALL.md` 或仓库的 `docs/installation/zenoh-udp-adapter.md`。

该步骤需要另行构建/导入 adapter 镜像，准备并保留两条 pair 的 state，分配全网唯一 service key，确认 router ACL 放行这些 key，然后依次 prepare/install/verify。它使用现有 peering，在每个 Gateway 中新增 adapter 和 bridge；原生三个容器变为五个。

当前 prepare 要求源 Secret 含 `config.json5`、`ca.crt`、`tls.crt`、`tls.key`。本文新装示例直接满足该要求。旧 `.pem` 配置需按 UDP 手册添加内容一致的兼容键，保留原引用。

两类脚本的职责：

| 脚本 | 作用 |
| --- | --- |
| 控制面包 scripts/install.sh | 安装 CRD 和基础 Liqo，不创建 RAA/peering |
| UDP adapter 包 scripts/manage.py | 管理已有 Gateway 的插件模板、配置副本、安装状态和回滚 |

只使用控制面 Zenoh 功能，不需要执行 UDP adapter 安装。验证数据面时还要检查 Gateway loopback endpoint、bridge/adapter 流量以及跨集群实际 UDP 回包，不能用控制面 REST 结果替代。

## 13. 已有环境升级、证书更新和回退

### 13.1 保存当前配置再升级

沿用有效 kubeconfig、当前 ClusterID、RAA、peering 和 UDP adapter state。备份应保存到私有目录：

```bash
export BACKUP="$WORK/backup/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -m 700 "$BACKUP"
for node in 201 202 203; do
  config="$WORK/kubeconfigs/$node.yaml"
  helm --kubeconfig "$config" get values liqo -n liqo -a > "$BACKUP/values-$node.yaml"
  kubectl --kubeconfig "$config" -n liqo get secret zenoh-config -o json > "$BACKUP/zenoh-config-$node.json"
  kubectl --kubeconfig "$config" -n liqo get raa -o yaml > "$BACKUP/raa-$node.yaml"
done
```

备份 Secret 包含私钥，只存文件，不打印到日志。升级前核对新 Chart/CRD 与已有 values 的兼容性，显式更新目标组件的镜像引用；直接复用旧 values 可能继续固定旧镜像。仅修改 controller-manager 不能替代旧 Virtual Kubelet/CRD Replicator 的升级。

确认要保留的自定义项和新的镜像设置后，以已审阅的 values 调用控制面包安装脚本，逐集群完成升级，再执行第 9～11 节。升级不重新生成 ClusterID，不重复创建同目标 RAA，不重新发起已经存在的资源消费关系。

Fabric ping 修复会使 Gateway 模板恢复显式 ping 设置。安装了自定义/UDP Gateway 模板的环境，需要按其归属检查是否采用新模板，不能仅升级基础 Chart 就假设所有已有自定义模板已同步变化。

### 13.2 Zenoh 配置和客户端证书更新

当前源码根据源 Secret Data 内容计算摘要，更新 backend/listener PodTemplate，触发正常滚动更新。只改 metadata 不触发重启。旧 `6f94b709` 原始实现没有这一重载功能。

安装 UDP adapter 且已有 tenant 配置副本时，先使用修复后的 controller-manager 和新版 `manage.py`，以原完整 state 注册：

```bash
export UDP_BUNDLE=/absolute/path/to/updated-udp-adapter-package
export STATE=/absolute/path/to/existing-pair-state-root
python3 "$UDP_BUNDLE/scripts/manage.py" sync-config --state "$STATE/201-202"
python3 "$UDP_BUNDLE/scripts/manage.py" sync-config --state "$STATE/201-203"
```

命令先核对集群 ID、Gateway UID、模板引用、pair 归属和旧副本 Data/Type。namespace 上的来源授权和副本受管理标记由管理员操作建立；租户 Secret 写入者不能仅靠自行贴标签取得集群凭据。副本必须可写，不可变副本需要管理员处理。

注册后更新各集群的 `liqo/zenoh-config`，控制器同步授权副本的 Data/Type，并使引用副本的 Gateway 更新摘要并滚动。源 Secret 本身不复制 tenant-specific metadata，也不会自动创建被删除的副本；需要时用原 state 重新注册/创建。

以 202 为例，新证书/私钥应先在私有目录验证匹配，并由当前 router 的 CA/ACL 接受，再一次性更新。存在 `.pem` 等兼容别名时也要同步更新实际引用的键：

```bash
python3 - "$WORK/tls/202/new-tls.crt" "$WORK/tls/202/new-tls.key" \
  "$WORK/tls/202/client-rotation.json" <<'PY'
import base64, json, os, sys
from pathlib import Path
os.umask(0o077)
patch = {'data': {name: base64.b64encode(Path(path).read_bytes()).decode()
                  for name, path in [('tls.crt', sys.argv[1]), ('tls.key', sys.argv[2])]}}
p = Path(sys.argv[3])
p.write_text(json.dumps(patch))
p.chmod(0o600)
PY
kubectl --kubeconfig "$K202" -n liqo patch secret zenoh-config \
  --type=merge --patch-file "$WORK/tls/202/client-rotation.json"
```

随后核对源/副本内容摘要、PodTemplate 的 `liqo.io/zenoh-config-checksum`、新 Pod Ready，并重做真实请求验收。单副本 bridge/Gateway 滚动可能中断活动请求，提前安排维护窗口。证书签发、CA 信任迁移、router ACL 和 router 自身重载仍由运维流程协调，自动分发不等于自动完成这些操作。

### 13.3 回退边界

Helm history/rollback 只能处理 Helm 管理的部分，不会自动回滚外部 CRD schema、Zenoh Secret、router ACL 或动态生成资源。选择明确兼容的历史 revision，并保留更新后的有效凭据；不要把失败退出当成回退成功。

只把 `controlPlane.transport` 改成 `direct`，不会完整移除旧身份 Secret 的 listener/required 注解。需要切回 direct 时，应先验证管理 API 直连，制定身份/peering 重建和注解清理流程，再进行协议验收；本手册不将其列为一条 values 修改即可完成的操作。

## 14. 清理测试、解除 peering 和卸载

只清理本次创建的专用测试 namespace：

```bash
kubectl --kubeconfig "$K201" delete namespace "$DEMO_NS" --wait=true
```

等待对应远端测试资源回收。若该 namespace 不是本次专用资源，不执行整 namespace 删除。

完整解除前，先按业务要求取消其他 namespace offloading，迁回工作负载/数据；若安装 UDP adapter，先用原 state 按其手册回滚到原生 Gateway，并验证原生数据面。

本版 `unpeer` 没有 `--remote-zenoh-listener-address`。确认管理机通过两端管理员 kubeconfig 能直连 API，之后由 consumer 执行：

```bash
for config in "$K201" "$K202" "$K203"; do
  without_proxy kubectl --kubeconfig "$config" get --raw=/readyz
done
without_proxy "$LIQOCTL" unpeer --kubeconfig "$K201" --remote-kubeconfig "$K203"
without_proxy "$LIQOCTL" unpeer --kubeconfig "$K201" --remote-kubeconfig "$K202"
```

以上只覆盖本文两条消费关系。其他 peering、其他 consumer、反向消费关系需独立处理。如果管理机无法直连远端 API，先恢复符合当前 CLI 能力的管理访问，不向 unpeer 传入其不支持的参数。

确认不再有依赖这些 API 通路的 peering 后，才删除本次 RAA：

```bash
kubectl --kubeconfig "$K201" -n liqo delete raa remote-201-to-202 remote-201-to-203
kubectl --kubeconfig "$K202" -n liqo delete raa remote-202-to-201
kubectl --kubeconfig "$K203" -n liqo delete raa remote-203-to-201
```

listener 随 RAA 回收；共享 backend、Zenoh 配置 Secret 和 router 不会因此自动删除。完整卸载 Liqo 应使用对应版本的 `liqoctl uninstall` 流程并处理外部管理的 CRD，参考仓库 `docs/installation/uninstall.md`。仅 `helm uninstall` 不等于完成全部 Liqo 资源清理。

## 15. 故障定位和验收记录

| 现象 | 优先检查 |
| --- | --- |
| Helm 提示 fabric.config.ping 空值 | 是否仍使用旧源 Chart/旧归档；使用本文修复后的版本 |
| Fabric 报 unknown flag: --ping-* | 旧错误模板或遗留 extraArgs；Fabric 不接收 Gateway ping 参数 |
| ImagePullBackOff | 实际 CRI、节点架构、完整标签、是否所有可调度节点已导入 |
| bridge 报 TLS/文件错误 | Secret 键名、JSON5 内挂载路径、证书 SAN、CA/客户端身份及 ACL |
| RAA 一直未 Ready | backend/listener 的调度、镜像、Pod 状态，以及 Service/NodePort |
| RAA Ready，但 REST/peer EOF | 两端 backend、router 互联、ACL、发起方 listener 地址、HTTP/HTTPS 代理与 proxy-url |
| required=true 但缺少 listener | 本地同目标 RAA 和身份 Secret 注解协调是否完成 |
| Connection 未 Connected | 原生 WireGuard UDP Service、防火墙、路由与 Gateway ping；独立于 RAA Ready |
| exec/port-forward 失败 | Virtual Kubelet 入口认证、证书/授权、SPDY/WebSocket 协商，以及远端升级连接是否经过 Dialer |
| Virtual Kubelet 加载客户端 CA 失败 | 本地 extension-apiserver-authentication 的 client-ca-file 内容及 ServiceAccount 权限 |
| 证书副本不更新 | manager 版本、namespace 来源授权、managed/source 标记、pair 归属、immutable 状态 |
| 更新证书后 bridge 仍失败 | 新证书/私钥配对、实际配置引用、router 信任/ACL、Pod 摘要和滚动是否完成 |
| unpeer 不认识 listener 参数 | 本版仅 peer/authenticate 支持该参数，按第 14 节管理路径处理 |

常用日志命令：

```bash
kubectl --kubeconfig "$K202" -n liqo logs deployment/liqo-zenoh-api-backend --tail=100
kubectl --kubeconfig "$K201" -n liqo logs \
  "deployment/liqo-zenoh-api-listener-$ID202" --tail=100
kubectl --kubeconfig "$K201" -n liqo logs deployment/liqo-controller-manager --tail=100
kubectl --kubeconfig "$K201" -n liqo get events --sort-by=.lastTimestamp
```

每次实际部署记录包 SHA256、sourceCommit、镜像 ID、集群版本/ID、RAA/listener 端口、四方向 REST 返回值、资源卸载和流式操作结果、数据面回包以及临时资源清理结果。日志/公开记录中不保存 kubeconfig、私钥、Secret Data 或含凭据的 last-applied 注解。

本文源码/Chart 静态检查与 shell/示例编译不构成一次新的集群部署验收。历史环境测试的结论也不能替代当前安装后的上述检查；高可用、长期负载、CA 无中断迁移和 WebSocket 路径需要各自独立验证。
