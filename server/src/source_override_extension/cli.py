import logging

import click
import uvicorn


class HealthCheckFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "/healthz" not in record.getMessage()


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(module)-10s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logging.getLogger("uvicorn.access").addFilter(HealthCheckFilter())


def configure_logging(log_level: str) -> None:
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.getLogger().setLevel(level)
    logging.getLogger("uvicorn").setLevel(level)
    logging.getLogger("uvicorn.error").setLevel(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


@click.group(name="source_override_extension")
def commands():
    pass


@commands.command("server")
@click.option("--host", default=None, help="API bind host")
@click.option("--port", type=int, default=None, help="API bind port")
@click.option(
    "--log-level",
    default=None,
    type=click.Choice(["debug", "info", "warning", "error"], case_sensitive=False),
    help="Uvicorn log level",
)
def run_server(host: str | None, port: int | None, log_level: str | None):
    """Run the source override extension backend."""
    from .server import create_app
    from .settings import Settings

    overrides = {}
    if host is not None:
        overrides["HOST"] = host
    if port is not None:
        overrides["PORT"] = port
    if log_level is not None:
        overrides["LOG_LEVEL"] = log_level

    settings = Settings(**overrides)
    configure_logging(settings.log_level)
    application = create_app(settings)

    uvicorn.run(
        application,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
        log_config=None,
    )


if __name__ == "__main__":
    commands()
