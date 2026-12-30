FROM nginx:1.31-alpine

COPY web/nginx.conf /etc/nginx/conf.d/default.conf
COPY web/index.html web/app.js web/style.css /usr/share/nginx/html/

EXPOSE 80

HEALTHCHECK --interval=10s --timeout=3s --retries=5 --start-period=5s \
  CMD wget -q -O - http://127.0.0.1/healthz | grep -q '"status":"ok"' || exit 1
