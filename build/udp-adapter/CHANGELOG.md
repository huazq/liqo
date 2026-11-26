# UDP adapter 安装文档变更记录

## [Unreleased]

### Changed

- 2026-10-19：重写 201→202、201→203 UDP adapter 数据面部署手册，同步仓库入口与离线安装包说明。
- 区分初次切换、已有安装维护、回滚与证书兼容步骤；明确 state 中 kubeconfig 路径、prepare 限制、单副本和有限重试的含义。
- 按脚本说明四个 addon release、部署/回滚顺序、实际 UDP 回包及 Zenoh 路径检查，保留历史丢包事实和当前未重新部署的边界。
- 审查范围：INSTALL.md、docs/installation/zenoh-udp-adapter.md 及引用的脚本、示例、Chart 和历史记录；本次不修改运行时代码或部署集群。
- 独立审查与历史证据复核完成；静态检查及审查结论见 `REVIEW.md`。细化分阶段验收，避免第一条切换后提前检查尚未安装的第二条。
