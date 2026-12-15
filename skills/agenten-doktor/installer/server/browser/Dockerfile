# Browser-Wache: Chromium und Python aus dem Playwright-Image (fest per Digest), dazu das passende Python-Paket.
# Update bewusst: Digest und Version gemeinsam tauschen (Chromium und Paket muessen zusammenpassen).
FROM mcr.microsoft.com/playwright/python@sha256:3de745b23fc4b33fccbcb3f592ee52dd5c80ce79f19f839c825ce23364e403c1
RUN pip install --no-cache-dir --break-system-packages playwright==1.57.0
