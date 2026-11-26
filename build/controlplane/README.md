# 控制面安装包构建

从仓库根目录执行：

```bash
python3 build/controlplane/package.py
```

依赖 Python 3/PyYAML、Git、Go、Docker 和 Helm。本机须存在与目标架构一致、支持 raw TCP/stream/metrics 参数的 Zenoh bridge 镜像。默认使用 `liqo-zenoh-bridge-tcp:compat-1.10`、Go 1.25.5、linux/amd64。

```bash
python3 build/controlplane/package.py --output /path/to/new-output \
  --arch amd64 --bridge-image liqo-zenoh-bridge-tcp:compat-1.10
```

脚本构建 Liqo 组件、证书初始化镜像和改造版 liqoctl，生成控制面 Helm Chart 并进行镜像完整性检查，导出独立 installer 和 images 归档以及校验文件。镜像保留原生 Liqo 数据面依赖；Zenoh 数据面实验不在本次范围。构建过程中不推送仓库、不访问或修改 Kubernetes 集群。

输出默认位于 `dist/controlplane/`。重复构建使用新的输出目录；构建需要可用 Go modules 与容器基础镜像/APK 仓库。离线安装不要求离线构建。目标集群部署说明见 `INSTALL.md`。

中文部署主手册：[`INSTALL.md`](INSTALL.md)，仓库文档入口为
[`docs/installation/zenoh-controlplane.md`](../../docs/installation/zenoh-controlplane.md)。两份正文同步维护；
修改部署说明后，发布时也须同步安装包 README、Chart README 和校验文件。

本次手册的独立审查与静态检查记录见 [`REVIEW.md`](REVIEW.md)。
