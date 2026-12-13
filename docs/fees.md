# 订单费用策略

## 内置配置

原有的 `{"fixed":"1","rate":"0.001"}` 仍按每笔成交的固定费和比例费之和计费。
SDK 和 CLI 也可以在场景的 `fees` 中指定每笔最低费用。

```json
{"fixed":"0.5","rate":"0.001","minimum":"2"}
```

每笔非零成交先取 `max(minimum, fixed + rate × quantity × price)`，
再按 `ROUND_HALF_UP` 舍入到分。100 元预算、10 元开盘价时可买 9.8 股，
费用为 2 元，账户合计扣款 100 元。零成交不收费。

## SDK 自定义费用

`FeePolicy.raw_fee(order: ExecutionQuote) -> Decimal` 收到标的、方向、正股数和单价。
下例对 EQUITY 卖出收取额外比例费。示例场景的 `fees` 为
`{"policy":"sale-v1","rate":"0.001"}`。

```python
from dataclasses import dataclass
from decimal import Decimal
from flowfolio import D, ExecutionQuote, Scenario, run

@dataclass(frozen=True)
class SaleFee:
    policy: str
    rate: Decimal
    monotone_buy_cost = True

    def raw_fee(self, order: ExecutionQuote) -> Decimal:
        if order.side == "sell" and order.symbol == "EQUITY":
            return self.rate * order.quantity * order.price
        return D(0)

def parse_sale_fee(config):
    rate = D(config["rate"])
    if not D(0) <= rate <= D(1):
        raise ValueError("invalid sale rate")
    return SaleFee(config["policy"], rate)

scenario = Scenario.load("scenario.json", fee_policies={"sale-v1": parse_sale_fee})
result = run("strategies/threshold_rebalance", scenario)
```

`Scenario.from_dict` 接受同一个 `fee_policies` 参数。调用者显式提供受信任的工厂，
场景文件不能指定 Python 模块路径。未注册的策略会被拒绝。自定义策略限 SDK 使用，
验证保存的结果时请用同一工厂还原场景。

- 工厂负责参数校验，返回冻结的 dataclass。其字段序列化后须与场景的 `fees` 一致，
  包括版本化的 `policy` 标识。这份配置参与场景哈希并写入 manifest。
  框架不散列工厂源码，变更算法时必须更换标识。
- 报价函数必须无副作用，返回未舍入、非负、有限的 Decimal。框架统一舍入。
  二分查找、原生引擎试算、实际成交和流水验证都可能重复调用报价函数。
- 对给定标的和价格，随股数增加，买入名义金额加上舍入后的费用必须单调不减。
  框架要求模型显式声明 `monotone_buy_cost = True`，不尝试证明任意函数的单调性。
  会导致总成本下降的阶梯折扣不适用。
- 最低费和自定义报价要求引擎声明 `fee_policy` 能力。引擎可调用
  `quote_fee(policy, symbol, side, quantity, price)` 计算协议费用，并报告实际成交费用。
  固定费与比例费配置仍分别要求对应能力。
