# Small, official nginx image (Alpine Linux based)
FROM nginx:1.27-alpine

# Where the backend lives. Can be changed at "docker run" time with -e BACKEND_URL=...
ENV BACKEND_URL=http://app-backend:8000

# nginx turns files in /etc/nginx/templates/ into real config at startup,
# replacing ${BACKEND_URL} with the environment variable's value
COPY default.conf.template /etc/nginx/templates/default.conf.template

# The web page
COPY index.html /usr/share/nginx/html/index.html

EXPOSE 80

# Docker checks nginx is serving every 30 seconds
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://localhost/healthz || exit 1
