# UDP adapter 安装部署手册审查记录

日期：2026-10-19。

## 结论与范围

重写稿已完成独立审查和证据复核，未发现仍未解决的、会阻断本文部署步骤的确定性文档问题。本次只重写文档和同步包内说明，没有对 201/202/203 集群执行部署、回滚、Secret patch 或流量测试；2026-10-13 的现场记录保留为历史证据。

主文件为 `build/udp-adapter/INSTALL.md`、`docs/installation/zenoh-udp-adapter.md`，两份正文一致。审查依据包括 manage.py、render.py、check-udp.sh、verify.py、实际打包 Chart/manifest、三个测试 YAML、镜像内 udp-probe 帮助以及历史记录。使用 codex-review 流程在隔离 Git 副本运行独立 `codex review --uncommitted`，原工作区其他变更及暂存区保持原状。

## 本次补齐与澄清

| 项目 | 手册处理 |
| --- | --- |
| 初次安装与已有安装容易混用 | 初次从原生模板 prepare；已安装时复用完整 state，不重新生成。 |
| 证书键名兼容 | 明确当前脚本强制要求 .crt 键；给出在安装前从 .pem 添加同内容别名的可选步骤，保留原配置和键。 |
| 基线测试依赖镜像 | 明确先导入镜像，再创建测试 Pod 做原生基线，随后 prepare/install。 |
| state 和 kubeconfig 迁移 | 说明后续操作读取 state 内的绝对路径，普通 Pod 换名与 Gateway 对象 UID 变化不同。 |
| 分阶段部署与回滚 | 服务端先安装、客户端先回滚；第一条链路先做回包复查，双链路 verify 等全部安装后执行。 |
| 失败处理 | prepare 失败可留不完整本地目录；部署异常只尝试回滚，不宣称 --atomic 保证整个双集群事务。 |
| 验收边界 | 区分 Ready/Connected、六项 UDP 有限重试和 Zenoh 路径；不把它们写成零丢包统计或网络强制隔离。 |
| 测试资源清理 | 使用工作目录中的 YAML 修改 nodeName，仅清理确认属于本次专用测试的 namespace。 |
| 历史结果 | 明确时间边界；对原工作区和补齐后的隔离副本核验，29 个证据文件存在，报告引用的六个链接可读。 |

独立审查最初提示历史结果目录缺失，核查后确认是隔离副本未复制该上下文，补齐并复核后该发现已撤回，不属于原手册的断链问题。

## 实际检查

- 17 段 Bash 代码块通过 `bash -n`；两份正文一致。
- 实际打包 Chart 的 client/server 两种 values 均通过 `helm lint` 和 `helm template`；Liqo 占位表达式保留。
- 包内 manage/render/check-udp 脚本与仓库源码一致，文档所列参数与 manage.py 帮助一致。
- 证书别名示例使用模拟 Secret 验证：添加缺失键、保留已有键、源键缺失时拒绝，未访问真实证书。
- 实际镜像内 udp-probe 帮助包含 --allow-fragmentation、--address、--payload、--timeout；镜像以 --network none 运行帮助命令。
- 安装包说明发布时校验 Chart README 之外的文件内容不变、镜像归档不变，并重新生成安装包及校验文件。
