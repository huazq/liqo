# 控制面安装文档变更记录

## [Unreleased]

### Changed

- 2026-12-07：控制器生成独立的 Listener/Backend 运行配置，补齐 Zenoh 连接重试默认值并保留用户显式配置；原始源 Secret 保持运维管理。
- Liqo 到 Listener 的 TCP 拨号增加可取消、总时限 10 秒的有限重试；API 请求与 watch 的恢复仍由上层客户端负责。

- 2026-11-26：修复源 Chart 的 Fabric ping 参数归属，恢复 Gateway Client/Server 对
  `networking.gatewayTemplates.ping` 的配置，移除打包阶段的模板绕过逻辑。
- 增加源 Chart 默认值、自定义 ping 值和 direct/zenoh 模式的渲染回归测试。
- 重写完整使用流程，包含可直接编译的只读 API 探针、资源卸载和流式验收、证书更新及卸载，
  不再依赖未随源码提供的历史探针；新配置示例统一使用 `.crt`/`tls.key`，支持直接衔接 UDP adapter。
- 2026-10-19：重写 Zenoh 控制面离线安装手册，以 201→202、201→203 为例给出管理机执行的完整步骤、变量和验收结果；同步仓库文档与安装包说明。
- 分开说明新装、原地更新、完整重装和卸载；澄清 CRD 管理、四条 API 通路与两条 peering、TCP listener 与 UDP Gateway 端口的区别。
- 修正 direct 回退会自动清理旧注解的假设，并说明 Ready、直连 kubectl、历史验证记录与真实 Zenoh 协议验收的边界。
- 审查范围：`INSTALL.md`、`docs/installation/zenoh-controlplane.md`，及其引用的安装脚本、CLI 参数、示例和控制器实现；本次不修改运行时代码或重新部署集群。
- 独立审查后修正协议验收的固定仓库路径；复核通过。审查方法、发现与检查结果见 `REVIEW.md`。
