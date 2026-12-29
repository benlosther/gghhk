# Playwright image already ships chromium + all the system libs.
FROM mcr.microsoft.com/playwright/python:v1.55.0-jammy

ENV PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    HEADLESS=true \
    MAX_CONCURRENT=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py engine.py ./

RUN mkdir -p data/files

CMD ["python", "bot.py"]
