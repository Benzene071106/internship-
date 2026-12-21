import argparse

from aiohttp import web
import yaml

from .app import create_app, load_config
from .tracing import setup_from_env


def main():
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
    web.run_app(create_app(config), host=args.host, port=config.port, loop=loop,
                access_log=None, handler_cancellation=True)


if __name__ == "__main__":
    main()
