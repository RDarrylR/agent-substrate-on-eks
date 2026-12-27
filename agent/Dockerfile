FROM public.ecr.aws/docker/library/python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY case_agent.py server.py ./

ENV PYTHONUNBUFFERED=1
CMD ["python", "server.py"]
