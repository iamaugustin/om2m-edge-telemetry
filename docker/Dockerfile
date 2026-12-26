FROM eclipse-temurin:8-jre-alpine

WORKDIR /opt/om2m

COPY . /opt/om2m/

RUN chmod +x /opt/om2m/start.sh

EXPOSE 8080 8282

CMD ["sh", "./start.sh"]
