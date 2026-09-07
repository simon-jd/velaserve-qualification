"""Pinned, opt-in read-only scheduler observer. No scheduling decisions are changed."""
import os

if os.environ.get("QUALIFICATION_OBSERVE") == "1":
    import functools
    import hashlib
    import inspect
    import json
    import time
    from vllm.v1.core.sched.scheduler import Scheduler

    expected = "4b79ab760c3864af6838d555c01335deea3aac97c9be2be415fa0e5dab32f07e"
    actual = hashlib.sha256(open(inspect.getsourcefile(Scheduler), "rb").read()).hexdigest()
    if actual != expected:
        # sitecustomize exceptions are otherwise swallowed by Python startup.
        os.write(2, b"FATAL: qualification scheduler source hash mismatch\n")
        os._exit(78)

    def emit(row):
        row.update(schema="qualification.engine/v1", wall_ns=time.time_ns(), pid=os.getpid(), scheduler_sha256=actual)
        path = os.environ["QUALIFICATION_ENGINE_LOG"]
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
        try:
            data = (json.dumps(row)+"\n").encode()
            if os.write(fd, data) != len(data):
                os._exit(74)
        finally:
            os.close(fd)

    def state(scheduler):
        pool = scheduler.kv_cache_manager.block_pool
        return {"live_requests": len(scheduler.requests), "free_blocks": pool.get_num_free_blocks(),
                "usable_blocks": pool.num_gpu_blocks-1, "deferred_groups": len(scheduler.deferred_frees)}

    original_free = Scheduler._free_blocks

    @functools.wraps(original_free)
    def free_blocks(self, request):
        before = state(self)
        result = original_free(self, request)
        emit(dict(event="request_freed", request_id=request.request_id, status=request.status.name,
                  prompt_tokens=request.num_prompt_tokens, computed_tokens=request.num_computed_tokens, output_tokens=len(request.output_token_ids),
                  request_present_after=request.request_id in self.requests, before=before, after=state(self)))
        return result

    original_drain = Scheduler._drain_deferred_frees

    @functools.wraps(original_drain)
    def drain(self):
        pending = len(self.deferred_frees)
        result = original_drain(self)
        if pending:
            emit(dict(event="deferred_drain", pending_before=pending, after=state(self)))
        return result

    Scheduler._free_blocks = free_blocks
    Scheduler._drain_deferred_frees = drain
    emit(dict(event="observer_installed"))
