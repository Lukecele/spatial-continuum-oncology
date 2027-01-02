FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE configs/ ./
COPY src ./src
COPY tests ./tests
RUN pip install --no-cache-dir -e . && python3 -m unittest discover -s tests -v
CMD ["python3", "-m", "unittest", "discover", "-s", "tests", "-v"]
