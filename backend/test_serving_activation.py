"""Deterministic checks for interruption and rollback of the shared pool."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from pytest import MonkeyPatch

spec = spec_from_file_location("serving_coordinator_under_test", Path(__file__).with_name("serving_activation.py"))
coordinator = module_from_spec(spec)
with MonkeyPatch.context() as patch:
    patch.setitem(sys.modules, "models", SimpleNamespace(Base=None, ServingPool=None, SessionLocal=None, engine=None))
    spec.loader.exec_module(coordinator)


def run_transition(phase, failures=()):
    pool = SimpleNamespace(active_run="previous", target_run="candidate",
                           phase=phase, ready_replicas=0, message=None)
    db = Mock()
    cluster = Mock()

    def wait(run, generation, progress):
        assert db.commit.call_count > 0
        if run in failures:
            raise RuntimeError("Replica failed to load")
        progress(3)

    cluster.wait.side_effect = wait
    coordinator.reconcile(db, cluster, pool)
    return pool, [call.args[0] for call in cluster.start_rollout.call_args_list]


def test_activation_only_publishes_verified_candidate():
    pool, rollouts = run_transition("queued")
    assert rollouts == ["candidate"]
    assert (pool.phase, pool.active_run, pool.target_run, pool.ready_replicas) == ("ready", "candidate", None, 3)


def test_failed_activation_restores_previous_model():
    pool, rollouts = run_transition("queued", ("candidate",))
    assert rollouts == ["candidate", "previous"]
    assert (pool.phase, pool.active_run, pool.target_run, pool.ready_replicas) == ("rolled_back", "previous", None, 3)


def test_interrupted_rollouts_resume_by_verifying_previous_model():
    for phase in ("activating", "rolling_back"):
        pool, rollouts = run_transition(phase)
        assert rollouts == ["previous"]
        assert (pool.phase, pool.active_run, pool.ready_replicas) == ("rolled_back", "previous", 3)


def test_failed_rollback_keeps_pool_unavailable():
    pool, rollouts = run_transition("rolling_back", ("previous",))
    assert rollouts == ["previous"]
    assert (pool.phase, pool.active_run, pool.target_run, pool.ready_replicas) == ("unavailable", "previous", None, 0)
