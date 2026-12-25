FROM node:26.15.1-alpine AS builder

WORKDIR /app

COPY package*.json ./
RUN npm ci

COPY . .
RUN npm run build

FROM nginx:1.31.11-alpine AS runner

# Create non-root user matching k3s securityContext (1001:1001)
RUN addgroup --system --gid 1001 appgroup && \
    adduser --system --uid 1001 --ingroup appgroup appuser && \
    rm -rf /etc/nginx/conf.d/* /usr/share/nginx/html/* && \
    chown -R appuser:appgroup /var/cache/nginx /var/log/nginx

COPY --chown=appuser:appgroup nginx.conf /etc/nginx/nginx.conf
COPY --from=builder --chown=appuser:appgroup /app/dist /usr/share/nginx/html

USER appuser

EXPOSE 3000

CMD ["nginx", "-g", "daemon off;"]
