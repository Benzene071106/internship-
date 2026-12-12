"""Observe asyncio task counts without modifying the gateway package."""
import asyncio
from contextlib import suppress
import os
from pathlib import Path

from gateway import __main__ as cli


def main():
    create = cli.create_app

    async def tasks(_):
        async def sample():
            path = Path(os.environ["STRESS_TASK_SAMPLES"])
            with path.open("a", encoding="utf-8") as file:
                while True:
                    file.write(str(len(asyncio.all_tasks())) + "\n")
                    file.flush()
                    await asyncio.sleep(0.2)

        task = asyncio.create_task(sample())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def instrument(config):
        app = create(config)
        app.cleanup_ctx.append(tasks)
        return app

    cli.create_app = instrument
    cli.main()


if __name__ == "__main__":
    main()
