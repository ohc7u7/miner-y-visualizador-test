# Diagnostico Miner y Visualizer

Este sistema debera extraer solo los nombres de los metodos y funciones de los repositorios populares/mejores rankeados de todo Github, los tokeniza y muestra en tiempo real el ranking en vivo de todas las palabras mas usadas.

## Estructura del proyecto

```
├── docker-compose.yml
├── miner/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── main.py
└── visualizer/
    ├── Dockerfile
    ├── package.json
    ├── server.js
    └── public/
        └── index.html
```

## Cómo ejecutar

### Requisitos
- Docker y Docker Compose
- GitHub Personal Access Token 

### Pasos

1. Crear archivo `.env` en la raíz:
   ```
   GITHUB_TOKEN=el-token-de-github-va-aca ej: ghp_123... 
   ```

2. Levantar todo con un solo comando:
   ```bash
   docker-compose up --build
   ```

3. Abrir en el navegador:
   ```
   http://127.0.0.1:3000
   ```

4. Para detener:
   ```bash
   docker-compose down / CTRL + C (x2)
   ```

> **Nota**: Se uso `127.0.0.1` en lugar de `localhost`. si es que no llegase a funcionar el `localhost`.

## Decisiones de diseño

### Miner (Productor)
- Se filtran keywords reservadas de ambos lenguajes y palabras de un solo caracter.
- El cliente HTTP tiene reintentos con backoff para manejar rate limits de GitHub.
- Se usa la API de Git Trees para obtener el arbol de archivos completo en una sola peticion, sin clonar los repositorios que ya se emitieron.

### Visualizer (Consumidor)
- Las frecuencias se mantienen en un -Map- en memoria.
- En el apartado de mostrar se puede configurar cuantas palabras se quiere visualizar en el momento.
- El ranking en vivo se emite a cada segundo por Socket.io

### Infraestructura
- Redis usa healthcheck para que el miner y visualizer no arranquen hasta que el broker este listo.
- Los dockerfiles copian las dependencias antes del codigo fuente para aprovechar el cache de capas de Docker.

## Tecnologías

- **Miner**: Python 3.11, requests, redis-py, javalang, ast
- **Visualizer**: Node.js 20, ioredis, socket.io
- **Frontend**: Chart.js, Socket.io Client
- **Infra**: Docker, Docker Compose, Redis 7 Alpine
