"""Start joju on the local machine. Use Gunicorn behind HTTPS in production."""
import os

from flask_migrate import upgrade
from waitress import serve

from app import create_app


if __name__ == "__main__":
    app = create_app()
    if app.config["PRODUCTION"]:
        raise SystemExit("Use the production entry point documented in README.md.")
    with app.app_context():
        upgrade()
    if app.config["DEMO_MODE"]:
        result = app.test_cli_runner().invoke(args=["seed-demo"])
        if result.exit_code:
            raise result.exception
        print(result.output.strip())
    port = int(os.getenv("LOCAL_PORT", "5050"))
    print(f"joju is ready at http://127.0.0.1:{port}", flush=True)
    # Keep permitted guest payloads in memory even when a PDF includes a large logo.
    limit = max(app.config["MAX_CONTENT_LENGTH"], 16 * 1024 * 1024)
    serve(app, host="127.0.0.1", port=port, threads=6,
          max_request_body_size=limit, inbuf_overflow=limit+1,
          outbuf_high_watermark=limit, outbuf_overflow=2*limit)
