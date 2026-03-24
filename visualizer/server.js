const http = require("http");
const fs = require("fs");
const path = require("path");
const { Server } = require("socket.io");
const Redis = require("ioredis");

const PORT = process.env.PORT || 3000;
const REDIS_HOST = process.env.REDIS_HOST || "redis";
const REDIS_PORT = parseInt(process.env.REDIS_PORT || "6379", 10);
const CHANNEL = "words";
const DEFAULT_TOP_N = 15;
const BROADCAST_INTERVAL = 1000;

const PUBLIC_DIR = path.join(__dirname, "public");

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".gif": "image/gif",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
};

function serveStatic(req, res) {
  let urlPath = req.url === "/" ? "/index.html" : req.url.split("?")[0];
  const filePath = path.join(PUBLIC_DIR, path.normalize(urlPath));

  if (!filePath.startsWith(PUBLIC_DIR)) {
    res.writeHead(403);
    res.end("Forbidden");
    return;
  }

  fs.readFile(filePath, (err, data) => {
    if (err) {
      res.writeHead(404);
      res.end("Not Found");
      return;
    }
    const ext = path.extname(filePath).toLowerCase();
    res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
    res.end(data);
  });
}

const server = http.createServer(serveStatic);
const io = new Server(server, { cors: { origin: "*" } });

const wordFreq = new Map();
let totalWords = 0;

function setupRedis() {
  const sub = new Redis({
    host: REDIS_HOST,
    port: REDIS_PORT,
    retryStrategy(times) {
      const delay = Math.min(times * 500, 5000);
      console.log(`[Redis] Reconectando en ${delay}ms (intento ${times})...`);
      return delay;
    },
    maxRetriesPerRequest: null,
  });

  sub.on("connect", () => console.log(`[Redis] Conectado a ${REDIS_HOST}:${REDIS_PORT}`));
  sub.on("error", (err) => console.error("[Redis] Error:", err.message));

  sub.subscribe(CHANNEL, (err) => {
    if (err) console.error("[Redis] Error al suscribirse:", err.message);
    else console.log(`[Redis] Suscrito al canal: ${CHANNEL}`);
  });

  sub.on("message", (ch, word) => {
    if (ch !== CHANNEL) return;
    const w = word.trim().toLowerCase();
    if (!w) return;
    wordFreq.set(w, (wordFreq.get(w) || 0) + 1);
    totalWords++;
  });

  return sub;
}

function getRanking(topN) {
  const entries = Array.from(wordFreq.entries());
  entries.sort((a, b) => b[1] - a[1]);
  const top = entries.slice(0, topN);
  return {
    labels: top.map((e) => e[0]),
    values: top.map((e) => e[1]),
    totalWords,
    uniqueWords: wordFreq.size,
  };
}

io.on("connection", (socket) => {
  console.log(`[IO] Cliente conectado: ${socket.id}`);
  socket.topN = DEFAULT_TOP_N;

  socket.on("set-top-n", (n) => {
    const val = parseInt(n, 10);
    if (!isNaN(val) && val >= 1 && val <= 100) {
      socket.topN = val;
      socket.emit("ranking", getRanking(val));
    }
  });

  socket.on("disconnect", () => console.log(`[IO] Cliente desconectado: ${socket.id}`));

  socket.emit("ranking", getRanking(socket.topN));
});

setInterval(() => {
  for (const [, socket] of io.sockets.sockets) {
    socket.emit("ranking", getRanking(socket.topN || DEFAULT_TOP_N));
  }
}, BROADCAST_INTERVAL);

const redisSub = setupRedis();

server.listen(PORT, "0.0.0.0", () => {
  console.log(`[Server] Visualizer corriendo en http://0.0.0.0:${PORT}`);
});

process.on("SIGTERM", () => {
  redisSub.disconnect();
  server.close(() => process.exit(0));
});

process.on("SIGINT", () => {
  redisSub.disconnect();
  server.close(() => process.exit(0));
});
