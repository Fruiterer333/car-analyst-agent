"""Container entry point: offline by default; public access only via local proxy."""
import os
from server.dev import fake_app
from server.main import create_app


def application():
    mode = os.environ.get('DEMO_MODE', 'offline')
    if mode == 'offline':
        return fake_app()
    if mode == 'live':
        return create_app()
    raise ValueError('DEMO_MODE must be offline or live')


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(application(), host='0.0.0.0', port=8000)
