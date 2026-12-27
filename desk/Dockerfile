# Generate the Agent Substrate gRPC client from the vendored proto.
FROM public.ecr.aws/docker/library/python:3.13-slim AS stubs
RUN pip install --no-cache-dir grpcio-tools==1.86.1
COPY proto/ateapi.proto /src/ateapi.proto
RUN mkdir /out && python -m grpc_tools.protoc -I /src \
    --python_out=/out --grpc_python_out=/out /src/ateapi.proto

FROM public.ecr.aws/docker/library/python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=stubs /out/ ./
COPY casedesk/ ./casedesk/
ENV PYTHONUNBUFFERED=1
USER 65532
CMD ["uvicorn", "casedesk.app:app", "--host", "0.0.0.0", "--port", "8080"]
