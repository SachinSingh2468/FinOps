
from sqlalchemy import text

from app.database import Base, engine
from app import models  # noqa: F401


def main():
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
        print("PostgreSQL connection successful")

    Base.metadata.create_all(bind=engine)
    print("Database tables created or already exist")


if __name__ == "__main__":
    main()

