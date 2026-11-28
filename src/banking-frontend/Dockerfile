FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
COPY --from=reminder_overlay /layout/ ./src/layout/
RUN npm run build

FROM nginx:1.29-alpine
COPY --from=reminder_overlay /nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
COPY docker-config.sh /docker-entrypoint.d/40-trustroom-config.sh
RUN chmod +x /docker-entrypoint.d/40-trustroom-config.sh
ENV API_URL=http://localhost:8000/api \
    TRUSTROOM_URL=""
EXPOSE 8090
