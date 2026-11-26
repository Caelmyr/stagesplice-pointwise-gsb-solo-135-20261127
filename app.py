import os

from stagesplice.webapp import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host=os.environ.get("BIND_ADDRESS", "127.0.0.1"), port=int(os.environ.get("PORT", "19940")))
