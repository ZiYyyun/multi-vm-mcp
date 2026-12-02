from vm_mcp.jobs import TaskStore
from vm_mcp.models import TaskKind, TaskState


def test_create_update_and_get(tmp_path):
    store = TaskStore(tmp_path)
    task = store.create(TaskKind.COMMAND, "vm1", TaskState.RUNNING, {"a": 1})
    assert task.state is TaskState.RUNNING

    updated = store.update(task.id, state=TaskState.SUCCEEDED, data={"b": 2})
    assert updated.state is TaskState.SUCCEEDED
    assert updated.data == {"a": 1, "b": 2}

    fetched = store.get(task.id)
    assert fetched.data["b"] == 2
    store.close()


def test_list_filters(tmp_path):
    store = TaskStore(tmp_path)
    store.create(TaskKind.COMMAND, "vm1", TaskState.RUNNING)
    store.create(TaskKind.OPERATION, "vm1", TaskState.SUCCEEDED)
    store.create(TaskKind.COMMAND, "vm2", TaskState.SUCCEEDED)

    assert len(store.list(vm="vm1")) == 2
    assert len(store.list(kind=TaskKind.COMMAND)) == 2
    assert len(store.list(state=TaskState.SUCCEEDED)) == 2
    store.close()


def test_incomplete_operations_become_unknown(tmp_path):
    store = TaskStore(tmp_path)
    pending = store.create(TaskKind.OPERATION, "vm1", TaskState.RUNNING)
    command = store.create(TaskKind.COMMAND, "vm1", TaskState.RUNNING)

    assert store.mark_incomplete_operations_unknown() == 1
    assert store.get(pending.id).state is TaskState.UNKNOWN
    assert store.get(command.id).state is TaskState.RUNNING
    assert "重启" in store.get(pending.id).data["message"]
    store.close()
