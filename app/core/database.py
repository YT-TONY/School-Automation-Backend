# app/core/database.py

from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from app.core.config import settings

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,  # Keep False in high-traffic environments; SQL logging blocks I/O
    future=True,
    pool_size=25,            # Persistent warm connections per worker
    max_overflow=50,         # Burst capacity up to 75 connections per worker
    pool_timeout=30,         # Wait up to 30s for a free connection before failing
    pool_recycle=1800,       # Recycle connections every 30 mins to prevent stale sockets
    pool_pre_ping=True,      # Validate connection health before checkout
    connect_args={
        "command_timeout": 30,
        "server_settings": {"application_name": "school_saas_api"},
    },
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)

class Base(DeclarativeBase):
    pass

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session