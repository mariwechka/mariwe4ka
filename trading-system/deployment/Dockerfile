# Backend image: api, worker, research and telegram services all run from it.
FROM python:3.12-slim AS base
ARG VCS_REF=unknown
LABEL org.opencontainers.image.revision=${VCS_REF}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 NUMBA_CACHE_DIR=/tmp/numba
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
ARG DEV=0
RUN pip install -r requirements.txt && if [ "$DEV" = "1" ]; then pip install -r requirements-dev.txt; fi
COPY core core
COPY backend backend
COPY exchange_adapters exchange_adapters
COPY market_data market_data
COPY indicators indicators
COPY strategies strategies
COPY machine_learning machine_learning
COPY decision_engine decision_engine
COPY risk_management risk_management
COPY execution_engine execution_engine
COPY backtesting backtesting
COPY paper_trading paper_trading
COPY telegram_bot telegram_bot
COPY database database
COPY monitoring monitoring
COPY research research
COPY docs/research/experiments_2026-12-10_stage19.csv docs/research/
COPY tests tests
COPY pyproject.toml .
RUN useradd --uid 10001 --create-home ats && mkdir -p /app/data && chown ats /app/data
USER ats
CMD ["python", "-m", "backend.main", "api"]
