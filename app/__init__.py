import os
from pathlib import Path

from flask import Flask

from . import storage


def create_app(config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("ENERGY_SECRET_KEY"),
        DATA_DIR=Path(app.instance_path),
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
        MAX_READINGS=50_000,
    )
    app.config.update(config or {})
    if not app.secret_key:
        raise RuntimeError("Задайте ENERGY_SECRET_KEY перед запуском.")
    app.config["DATA_DIR"] = Path(app.config["DATA_DIR"])
    storage.init_app(app)

    from .routes import bp

    app.register_blueprint(bp)
    return app
