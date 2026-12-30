import argparse
import asyncio
import signal

from aiohttp import web
import yaml

from .app import GATEWAY, create_app, load_config
from .tracing import setup_from_env


async def drain_on_sigterm(app):
    """Replaces the handler of web.run_app, which closes every connection at once."""
    loop = asyncio.get_running_loop()
    tasks = []

    def leave():
        raise web.GracefulExit

    def stop():
        if not tasks:
            tasks.append(loop.create_task(app[GATEWAY].drain()))
            tasks[0].add_done_callback(lambda _: loop.call_soon(leave))
    loop.add_signal_handler(signal.SIGTERM, stop)


def allow_many_files():
    """Every request holds two sockets, and a Linux shell often allows 1,024 files. Beyond that, requests would get a 502."""
    try:
        import resource
    except ImportError:  # Windows has no such limit.
        return
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    except (ValueError, OSError):  # macOS refuses "unlimited".
        pass


def main():
    allow_many_files()
    parser = argparse.ArgumentParser(description="Run the streaming vLLM gateway")
    parser.add_argument("--config", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    try:
        config = load_config(args.config)
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    setup_from_env()
    try:
        import uvloop
    except ImportError:
        loop = None
    else:
        loop = uvloop.new_event_loop()
    app = create_app(config)
    if config.drain_s:
        app.on_startup.append(drain_on_sigterm)
    web.run_app(app, host=args.host, port=config.port, loop=loop,
                access_log=None, handler_cancellation=True)


if __name__ == "__main__":
    main()
