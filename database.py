from app import app
from models import db


def initialize_database():
    """
    Creates all database tables.

    The table structure comes from models.py.
    """

    with app.app_context():

        db.create_all()

        print(
            "Database initialized successfully."
        )


if __name__ == "__main__":

    initialize_database()