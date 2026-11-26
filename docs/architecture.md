# 架构与职责

## 请求链路

`CLI → FillAgent → LLMClient → tool_calls → 参数结构校验 → Hook 权限检查 → ToolManager → 工具结果 → LLM`。

`FillAgent` 持有本轮会话的 messages、任务提醒计数、上下文压缩器和 HookRegistry。每个实例独立注册 Hook，Stop 回调通过闭包访问所属实例，避免跨实例串用状态。

`ToolManager` 管理 JSON Schema、工具名与处理器的映射，将参数错误与执行异常转换成模型可读的字符串。它负责工具分发；导入算法、元数据、技能、模型协议分别由独立模块实现。

主 Agent 与子 Agent 共用 `tool_arguments.py`：先要求模型参数为 JSON 对象，再按当前可用工具的 Schema 校验字段类型、必填项、数组元素、枚举及额外字段。失败时返回对应调用的工具错误消息，不进入权限检查，模型可以修正后重试。JSON 解析失败不会用空对象代替。ToolManager 的直接调用也执行相同结构校验，避免错误参数修改任务清单等状态。

校验器仅实现现有工具使用的 Schema 子集；新增其他 Schema 类型或约束时需要扩展校验能力。参数结构通过不代表 SQL 或文件操作获准，权限仍由后续检查决定。

## 上下文压缩边界

常规和应急压缩均按完整工具调用组裁剪：assistant 的 `tool_calls` 与紧邻的全部工具结果不可拆开。消息数量是软阈值，超大调用组会整体保留；没有可移除的完整前缀时不额外调用摘要模型。输入历史必须本身符合调用与结果配对协议。

两条路径都返回独立消息副本，避免改变原始会话记录。每条工具结果的 `content` 受 `compact_max_tool_result_chars` 限制，包含截断提示；极小预算下提示也会缩短。此预算按字符计算，不代表整个请求的 token 上限。

## 数据执行边界

导入路径是 `ExcelImporter → MetadataManager / SQLite`，需要创建业务表并写数据。查询和两类导出通过 `database.connect_readonly` 打开现有数据库：URI `mode=ro`、`query_only` 和 authorizer 共同限制写入、ATTACH、PRAGMA 及扩展加载。SQL 关键词检查用于提前反馈，不作为最终权限边界。

ExcelImporter 以单个 Sheet 为事务单位，在替换表之前显式执行 `BEGIN IMMEDIATE`，将建表、数据插入和元数据更新一起提交。MetadataManager 接收外部连接时不提交、不关闭，失败向外抛出，由导入器统一回滚；独立调用仍自行管理事务。字段冲突在写入前拒绝。多 Sheet 保留部分成功的语义，失败 Sheet 的旧状态不变。

主 Agent 和子 Agent 共享 `permission_hook`，导入导出均进入用户确认流程。直接调用 ToolManager 属于内部编程接口，不触发交互 Hook，但查询、导出的数据库只读约束仍然生效。

## 子任务与技能

`task` 创建独立 messages 的 Subagent；其 ToolManager 过滤 task、load_skill、todo_write，限制递归派生。模型客户端可共享，任务清单和消息不共享。子任务只向主循环返回结果摘要。

内置技能作为 package data 安装。默认路径基于模块位置，因此从其他工作目录启动也能找到技能。SkillLoader 先建立目录，再按工具调用加载正文；可通过配置覆盖技能路径。

## 配置与持久化

Settings 在 CLI 加载 `.env` 后构造并验证，再注入 Agent。系统提示词独立放在 prompts.py。模型客户端可以通过 `llm_client` 参数注入，支持无需网络的回归测试。

MemoryManager 使用 Markdown 记忆和索引持久化。重置只清空会话，不删除记忆。每个用户请求执行结束时尝试提取记忆，并非只在退出进程时提取。

数据库、记忆默认仍相对于当前工作目录，以兼容已有数据；从其他目录运行时可用环境变量指定绝对路径。

## 当前限制

CLI 与权限确认仍是同步 input/print；没有提供 HTTP 服务或并发会话承诺。工具结果与 CSV 合并仍可能一次性读取大量数据。SQL 提前检查保留关键词策略，可能拒绝包含 DELETE 等字面量的合法查询。记忆质量与真实模型工具调用行为需要在目标服务验证。现有教学代码中的导入算法和模型重试策略仍值得在实际负载下继续改进。
