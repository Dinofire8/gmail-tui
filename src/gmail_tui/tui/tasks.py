import asyncio
import threading
from collections.abc import Callable


async def in_thread[T](function: Callable[..., T], *args) -> T:
    """Run blocking work off the UI thread.

    Unlike asyncio.to_thread, the thread is a daemon: a stalled connection or an
    abandoned browser login can't keep the app from quitting.
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()

    def finish(result, error) -> None:
        if future.done():  # the caller was cancelled
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)

    def run() -> None:
        result, error = None, None
        try:
            result = function(*args)
        except Exception as exception:
            error = exception
        try:
            loop.call_soon_threadsafe(finish, result, error)
        except RuntimeError:
            pass  # the app has quit

    threading.Thread(target=run, daemon=True).start()
    return await future
