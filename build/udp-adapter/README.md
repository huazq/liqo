# UDP adapter 打包工具

`INSTALL.md` 是安装包内的中文部署说明，覆盖 201→202、201→203 两条 peering 的准备、安装、流量验证、排障和回滚。`scripts/manage.py` 依赖现有 Liqo 控制面和 peering，只切换相应的 WireGuard 网关模板。

在仓库根目录构建：

```bash
python3 build/udp-adapter/package.py
```

为同一提交的不同构建分配唯一镜像标签，并指定输出目录：

```bash
python3 build/udp-adapter/package.py --output /path/to/new-output \
  --build-id retry-20261207t095007z
```

`--build-id` 与控制面使用相同值，每次发布更换；镜像、Chart、包名及示例中的镜像引用会同步更新。省略该参数时保留原有命名。

构建需要 Docker、Helm 3、Python 3、Go（脚本固定使用 `GOTOOLCHAIN=go1.25.5`）以及本地 `liqo-zenoh-bridge-tcp:compat-1.10` 镜像。源码编译 adapter、udp-echo 和 udp-probe；bridge 使用与已部署控制面相同的兼容镜像，manifest 明确记录预构建来源、镜像 ID 和版本。构建首先运行 adapter 测试，再检查镜像架构、Helm 两种模板及镜像归档完整性。

输出目录为 `dist/udp-adapter/`：独立安装包、两镜像离线包、外部校验文件和解压目录。脚本不会覆盖已有解压目录；重新构建前先移走旧产物。Helm chart 源码位于 `deployments/liqo-udp-adapter/`，仅创建 `WgGatewayClientTemplate` 或 `WgGatewayServerTemplate`；网关实际 Deployment 仍由 Liqo controller 创建。包内不附带管理员 kubeconfig、证书或 CRD。

现场结果：`docs/installation/udp-adapter-201-202-203.md`。adapter 主程序没有为了打包修改传输协议；udp-probe 增加了 Linux IPv4 分片开关，用于验证超过 MTU 的应用报文。

部署主手册：[`INSTALL.md`](INSTALL.md)，仓库入口为
[`docs/installation/zenoh-udp-adapter.md`](../../docs/installation/zenoh-udp-adapter.md)。两份正文同步维护；
发布时同步安装包与 Chart 的 README，并更新校验文件。

本次手册的独立审查与静态检查结果见 [`REVIEW.md`](REVIEW.md)。
