# 执行引擎与适配器开发指南

`ExecutionEngine` 通过 `execute(run)` 推进策略、处理订单、模拟成交并维护账户。
Reference 是原生执行引擎，位于 `flowfolio.engines.reference`。Backtrader 的数据和订单转换位于
`flowfolio.adapters.backtrader`，通过同名执行引擎模块接入。

## 接入执行引擎

在 `flowfolio.engines` 下新增 `foo.py`，在模块内定义一个可无参构造的具体
`ExecutionEngine` 子类。执行引擎提供 `name`、`version`、`engine`、`capabilities` 和
`execute(run)`。SDK 的 `engine="foo"` 和 CLI 的 `--engine foo` 按需加载该模块。
存在模块但缺少依赖，或具体执行引擎数量不为一时，加载器报告对应错误。
结果中 `manifest.execution_engine` 记录执行引擎的 `name` 和 `version`，
`manifest.engine` 记录 `engine` 提供的底层实现信息。

SDK 也接受 `run(package, scenario, engine=MyExecutionEngine())`。外部发行包可以声明：

```toml
[project.entry-points."flowfolio.engines"]
my-engine = "my_package.adapter:MyExecutionEngine"
```

CLI 可用 `--engine my-engine` 加载该插件。预检先确认协议支持场景和策略所需的能力，
再与执行引擎声明对照。执行引擎可实现 `availability() -> list[str]` 报告依赖或版本问题。
预检在加载策略代码之前运行。

## 生命周期

|调用|时机与职责|
|---|---|
|run.scenario|读取初始账户、行情、入金、费用和执行配置|
|run.initial(cash, positions, equity)|报告首行的原生初始账户和估值|
|run.flow(index)|读取下一期的外部投入，由执行引擎通过原生接口入账|
|run.open(index, cash, positions)|入账后传入账户快照，触发策略并获得 PreparedOrder 列表|
|run.record_fill(Fill(...))|从原生引擎读取实际成交股数、价格和费用，按原意图编号报告|
|run.native_reject(id, reason)|报告原生订单拒绝，已准备订单意外被拒时结果为 invalid|
|run.close(cash, positions, equity)|完成当期订单反馈后，提交原生账户和收盘估值|

引擎只需调用表中的 `Run` 接口。`Run` 管理执行进度、策略记忆和上一期反馈，内部由三个组件协作。

- `BudgetLedger` 维护跨期余额和当期可用预算。转移同时更新两者，订单预留只扣减当期可用预算。
- `OrderBatch` 每期新建，准备订单、核对待处理编号，在收盘时按意图顺序交付反馈。
- `TrajectoryRecorder` 记录资金流、决策、动作、反馈和估值，保留各期账户快照。

`protocol` 校验回调顺序、行情可见性、预算转移、订单资格、费用和反馈。
执行引擎退出后，`Run` 检查最终估值，调用独立 verifier 并返回 `RunResult`。

每条 PreparedOrder 包含原始意图、编号、股数、执行价格、费用、预留金额和裁剪标记。
适配器将请求送到第三方原生订单入口，由原生 broker 成交、扣费并更新现金和持仓。
当期开盘价用于计算可成交的股数，策略的行情快照只含此前可见的行情。

## 验证门槛

用三个独立策略运行固定案例，覆盖费用半分舍入、刚好花完预算、初始仓位、卖出清仓、
零初始账户、同日多单、跳空和拒绝。逐笔比较现金流、决策、意图、实际成交、账户和估值。
金额和股数的绝对容差为 1e-7，收益为 1e-10，费用和执行价必须完全相等。

`tests/test_conformance.py::test_native_engine_executes_and_accounts` 直接监测第三方引擎
成交时的现金扣减和持仓变化。新增适配器需提供同类测试，以及引擎版本和许可证记录。
