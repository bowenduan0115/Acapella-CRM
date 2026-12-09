"""Entry point for production servers, e.g. `gunicorn wsgi:app`."""
from crm import create_app

app = create_app()
