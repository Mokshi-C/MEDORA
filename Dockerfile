# Linux runtime for MEDORA / MediFlow AI Engine (enables real OR-Tools CP-SAT + LangGraph)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# libgomp1 is required by XGBoost / scikit-learn OpenMP threads on Debian slim.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-docker.txt ./
RUN pip install --no-cache-dir -r requirements-docker.txt

# Copy existing Phase 1-9 AI modules, bridge API, models, and datasets verbatim.
COPY hospital_intelligence_agent ./hospital_intelligence_agent
COPY intelligent_dispatch_agent ./intelligent_dispatch_agent
COPY resource_optimization_engine ./resource_optimization_engine
COPY mediflow_orchestrator ./mediflow_orchestrator
COPY dynamic_replanning ./dynamic_replanning
COPY phase8_validation ./phase8_validation
COPY integration_contract ./integration_contract
COPY ai_engine_api ./ai_engine_api
COPY backend/certificates ./backend/certificates
COPY mediflow_output ./mediflow_output
COPY hospital_intelligence_output ./hospital_intelligence_output
COPY phase8_output ./phase8_output
COPY verify_linux_full_e2e.py ./verify_linux_full_e2e.py

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/v1/health || exit 1

CMD ["uvicorn", "ai_engine_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
