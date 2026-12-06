FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY agent_simulator.py .
# Don't run as root. The key directory has to exist and belong to that user
# before the volume is mounted, so a fresh volume takes over the ownership.
RUN useradd --system --no-create-home buerge \
    && mkdir -p /srv/keys && chown buerge /srv/keys && chmod 700 /srv/keys
ENV SEAL_KEY_DIR=/srv/keys
USER buerge
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
