"""Hold the runtime's mutation lease for an entire application operation."""

from contextlib import ExitStack, contextmanager, nullcontext
from functools import wraps

from ragdb.domain.errors import StorageError


@contextmanager
def exclusive_mutation(gate):
    """Prevent cascading catalog deletes from racing active imports or rebuilds."""
    with ExitStack() as leases:
        if gate is not None:
            try:
                leases.enter_context(gate.rebuild())
            except StorageError as error:
                raise StorageError("资料导入、索引维护或全局重建正在进行，暂时不能删除集合。") from error
            gate.ensure_current()
        yield


def guarded_mutation(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        gate = self.operation_gate.ingestion() if self.operation_gate is not None else nullcontext()
        with gate:
            return method(self, *args, **kwargs)

    return wrapped
