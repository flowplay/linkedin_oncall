echo "[*] Spinning up mysql through docker"
docker run -p 3306:3306 --name mysql \
    -e MYSQL_ROOT_PASSWORD=1234 \
    -e MYSQL_ROOT_HOST=% \
    -d mysql:9.7
