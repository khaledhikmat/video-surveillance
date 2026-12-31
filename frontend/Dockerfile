# Stage 1: Build static React bundle
FROM node:22-alpine AS builder
WORKDIR /app

COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund

COPY . .
ARG VITE_API_KEY=dev-internal-key
ENV VITE_API_KEY=${VITE_API_KEY}
RUN npm run build

# Stage 2: Serve static assets with nginx and reverse proxy API routes
FROM nginx:1.27-alpine AS runtime

ENV PORT=80 \
    CONFIG_BACKEND_URL=http://configuration-backend:8001 \
    INFERENCE_BACKEND_URL=http://inference-backend:8000 \
    PROXY_API_KEY=""

COPY nginx.conf.template /etc/nginx/nginx.conf.template
COPY docker-entrypoint.d/10-render-nginx.sh /docker-entrypoint.d/10-render-nginx.sh
RUN chmod +x /docker-entrypoint.d/10-render-nginx.sh

COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80 8080
CMD ["nginx", "-g", "daemon off;"]
