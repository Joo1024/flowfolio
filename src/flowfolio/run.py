"""A single simulation and its mutable execution state."""
from decimal import localcontext
from platform import python_version

from . import protocol
from ._execution import BudgetLedger, OrderBatch, TrajectoryRecorder
from .model import (
    AccountState, DECIMAL_CONTEXT, Fill, PROTOCOL, RunResult, Scenario,
    StrategyDecision, VERSION, ZERO, freeze, plain,
)
from .package import StrategyPackage
from .engines import ExecutionEngine
from .verify import verify


class Run:
    """One execution of a scenario and a configured strategy on an execution engine."""

    def __init__(self, scenario: Scenario, strategy: StrategyPackage, parameters, engine: ExecutionEngine):
        self._scenario = scenario
        self._parameters = strategy.parameters(parameters)
        self._engine = engine
        self._package = strategy
        self._phase = "new"
        self._index = 0
        self._contribution = ZERO
        self._ledger = BudgetLedger(scenario.initial_account.budgets)
        self._state = freeze({})
        self._feedback = ()
        self._batch = None

    @property
    def scenario(self) -> Scenario:
        return self._scenario

    @property
    def parameters(self):
        return self._parameters

    @property
    def engine(self) -> ExecutionEngine:
        return self._engine

    def execute(self) -> RunResult:
        """Execute once and return the completed or unsupported result."""
        protocol.require_phase(self._phase, "new", "execute")
        self._phase = "initial"
        with localcontext(DECIMAL_CONTEXT):
            return self._execute()

    def _execute(self):
        scenario, package, execution_engine = self.scenario, self._package, self.engine
        reasons = protocol.compatibility(package, scenario, execution_engine)
        self._result = RunResult(manifest={
            "status": "unsupported" if reasons else "completed",
            "framework_version": VERSION,
            "protocol": PROTOCOL,
            "python": python_version(),
            "execution_engine": {"name": execution_engine.name, "version": execution_engine.version},
            "engine": plain(execution_engine.engine),
            "strategy": {
                "name": package.metadata["name"],
                "version": package.metadata["version"],
                "sha256": package.fingerprint,
            },
            "scenario": {"name": scenario.name, "sha256": scenario.fingerprint},
            "parameters": plain(self.parameters),
            "execution": plain(scenario.execution),
            "currency": scenario.currency,
            "fees": plain(scenario.fees),
            "capabilities": sorted(execution_engine.capabilities),
        })
        if reasons:
            self._result.diagnostics.extend(
                {"layer": "compatibility", "code": "unsupported", "message": reason}
                for reason in reasons
            )
        else:
            self._recorder = TrajectoryRecorder(self._result)
            self._strategy = package.instantiate(self.parameters)
            execution_engine.execute(self)
            protocol.require_complete(self._phase, self._index, len(scenario.bars))
            self._result.diagnostics.extend(verify(self._result, scenario))
            if self._result.diagnostics:
                self._result.manifest["status"] = "invalid"
        self._phase = "finished"
        return self._result

    def initial(self, cash, positions, equity):
        protocol.require_phase(self._phase, "initial", "record initial valuation")
        self._record_value(0, cash, positions, equity)
        self._phase = "ready"

    def flow(self, index):
        protocol.require_phase(self._phase, "ready", "read cash flow")
        protocol.require_next_bar(index, self._index, len(self.scenario.bars))
        day = self.scenario.bars[index].date
        return sum((flow.amount for flow in self.scenario.cashflows if flow.date == day), ZERO)

    def open(self, index, cash, positions):
        contribution = self.flow(index)
        protocol.validate_account(cash, positions, self._ledger.total + contribution)
        self._phase = "open"
        self._index = index
        self._contribution = contribution
        day = self.scenario.bars[index].date
        if self._contribution:
            self._ledger.credit("invest", contribution)
            self._recorder.contribution(day, contribution, self.scenario.currency)
        account = AccountState(cash, positions, self._ledger.balances)
        context = protocol.decision_context(
            self.scenario, index, account, self._feedback, self._state, contribution
        )
        decision = self._strategy.decide(context)
        if not isinstance(decision, StrategyDecision):
            raise TypeError("strategy must return StrategyDecision")
        self._state = freeze(decision.state)
        self._recorder.decision(day, self._state)
        self._batch = OrderBatch(day, self._ledger, self._recorder)
        return self._batch.prepare(
            decision.intents, positions, self.scenario.bars[index].open,
            self.scenario.fees, self.scenario.execution["insufficient_cash"],
        )

    def _feedback_order(self, intent_id):
        pending = self._batch.pending if self._batch else {}
        return protocol.feedback_order(self._phase, pending, intent_id)

    def record_fill(self, fill: Fill):
        order = self._feedback_order(fill.intent_id)
        self._batch.record_fill(order, fill)

    def native_reject(self, intent_id, reason):
        order = self._feedback_order(intent_id)
        self._batch.native_reject(order, reason)

    def close(self, cash, positions, equity):
        protocol.require_phase(self._phase, "open", "record close valuation")
        self._feedback = self._batch.finish()
        self._record_value(self._index, cash, positions, equity)
        self._phase = "ready"

    def _record_value(self, index, cash, positions, equity):
        protocol.validate_account(cash, positions, self._ledger.total, equity)
        self._recorder.valuation(
            self.scenario.bars[index].date, cash, positions, self._ledger.balances,
            equity, self._contribution if index else ZERO,
        )
