FROM python:3.13-slim
WORKDIR /app
COPY requirements.lock.txt /app/requirements.lock.txt
RUN pip install --no-cache-dir -r requirements.lock.txt
COPY backend /app/backend
COPY frontend /app/frontend
RUN useradd --create-home studio && mkdir /app/storage && chown studio:studio /app/storage
USER studio
EXPOSE 8008
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8008", "--workers", "1"]
