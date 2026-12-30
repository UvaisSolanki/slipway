FROM python:3.13-alpine
WORKDIR /app
COPY app.py version.txt ./
USER 10001
EXPOSE 8080
CMD ["python", "-u", "app.py"]
