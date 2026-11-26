# Zenoh 控制面安装手册审查记录

日期：2026-10-19。

## 审查结论

重写稿已完成独立审查及修订后复核，未发现仍未解决的、会阻断本文新装主流程的文档问题。本结论针对文档和本仓库固定版本实现；本次未操作 201/202/203 集群，不将 2026-10-13 的历史部署结果当作新的现场验收。

## 范围与方法

- 主手册：`build/controlplane/INSTALL.md`、`docs/installation/zenoh-controlplane.md`，两份正文一致。
- 依据：包内 install/import 脚本、三个集群的 values、RemoteAPIAccess/JSON5 示例、打包 Chart、包内 CLI 帮助、Zenoh controller、身份 Secret 处理代码和历史协议探针。
- 独立审查：使用 codex-review 流程在隔离 Git 副本运行 `codex review --uncommitted`，完成后对修订点复核。原仓库其他未提交工作和暂存区未纳入修改。

## 已发现并修正的问题

| 问题 | 修订 |
| --- | --- |
| 独立审查 P2：协议验收写死作者机器的仓库绝对路径，其他 checkout 无法照做。 | 改为先进入实际源码根目录，检查 go.mod 和探针文件，再编译。 |
| 原手册未给出完整的三集群对象和命令对应。 | 显式设置三个 kubeconfig、动态查询三个 Cluster ID，生成四个 RemoteAPIAccess，再由 201 发起两条 peering。 |
| listener 端口与 WireGuard Gateway 端口容易混淆。 | 明确本集群 TCP listener、远端 API TLS 地址、独立 UDP Gateway NodePort 的用途。 |
| 原回退段假定 direct 模式会自动清理旧 Zenoh 注解，源码未提供该保证。 | 删除该已验证式表述，写明原地切换与跨版本降级未验证，要求独立维护方案和协议验收。 |
| Ready 和普通直连 kubectl 容易被当作 Zenoh 已验收。 | 分开状态与真实协议检查，列出四方向探针字段及通过条件，不声称探针覆盖 attach。 |
| 重装步骤需明确 unpeer 的管理 API 前提及插件依赖。 | 在 unpeer 前检查两端 API 直连；UDP adapter 先按其 state 回滚，业务先取消 offloading，再解除 peering 和卸载。 |

## 实际完成的检查

- 19 段 Bash 代码块通过 `bash -n`；两份手册正文一致。
- 201、202、203 三份 values 均可用实际打包 Chart 执行 `helm template`。
- 手册所用 peer、unpeer、uninstall 参数与安装包内 liqoctl `--help` 一致。
- 第 8.2 节的协议探针使用 Go 1.25.5 在仓库内编译成功；本次未运行该探针对远端集群发请求。
- 对照 controller/Secret 代码核对 Ready、本地 listener 方向和 direct 回退边界；修订后独立复核通过。
- 发布说明同步至解压包 README 和打包 Chart README，重新生成安装归档与校验文件；发布过程检查 Chart 中 README 以外文件内容未变、镜像归档未变。

## 2026-11-26：源 Chart 修复与完整流程复核

先将已有源码、安装工具和说明提交为基线 `22095b81`，再修改 Fabric/Gateway 模板、删除打包时的参数过滤，并重写完整流程。

- 默认值和自定义 ping 值回归测试先复现 Fabric values 空值错误，修复后通过；覆盖 direct、zenoh 两种模式以及 Gateway Client/Server。
- 两种模式的源 Chart 均通过 `helm lint --with-subcharts` 与渲染检查。
- 从源码运行 Fabric、Gateway 的 `--help`，确认渲染后的 Fabric 参数和 Gateway ping 参数均由正确二进制支持。
- 完整手册中 33 段 Bash 通过 `bash -n`；生成的 RAA/Deployment 示例可解析为 YAML，内嵌只读 Go API 探针可编译，证书 patch 的 Python 语法有效。
- 两份完整手册正文一致，并通过仓库 Markdown lint；文档站点目录已添加入口。
- 按 `requesting-code-review` 进行独立只读复审，未发现仍需修正的具体问题。
- 本轮没有重新部署集群、构建发布全部运行镜像或运行远端探针；静态验证不作为新的集群连通性验收。
