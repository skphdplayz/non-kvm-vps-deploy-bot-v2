require("dotenv").config();

const os = require("node:os");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const {
  Client,
  GatewayIntentBits,
  REST,
  Routes,
  SlashCommandBuilder
} = require("discord.js");

const TOKEN = process.env.DISCORD_TOKEN;
const OWNER_ID = process.env.OWNER_ID;
const PREFIX = process.env.PREFIX || "!";

const APP_DIR = __dirname;

if (!TOKEN || !OWNER_ID) {
  console.error("Missing DISCORD_TOKEN or OWNER_ID in .env");
  process.exit(1);
}

const client = new Client({
  intents: [
    GatewayIntentBits.Guilds,
    GatewayIntentBits.GuildMessages,
    GatewayIntentBits.MessageContent
  ]
});

// 82 VPS MANAGEMENT COMMANDS

const COMMANDS = [
  "help", "ping", "status", "botinfo", "uptime",
  "host", "hostname", "os", "kernel", "arch",
  "node", "platform", "cpu", "cpu-cores", "cpu-model",
  "load", "ram", "memory", "swap", "disk",
  "disk-root", "storage", "network", "interfaces", "ip-info",
  "dns", "gateway", "processes", "process-count",
  "top-memory", "top-cpu", "users", "whoami",
  "home", "cwd", "date", "timezone", "env-info",
  "runtime", "system-info", "hardware", "temperature",
  "battery", "mounts", "filesystem", "inode",
  "open-files", "limits", "ports", "listening-ports",
  "routes", "ping-host", "trace-status", "http-check",
  "ssl-check", "dns-check", "git-status", "repo-info",
  "bot-version", "discord-ping", "guilds", "members",
  "channels", "invite-info", "permissions", "prefix",
  "set-prefix", "service-status", "service-list",
  "bot-logs", "restartbot", "updatebot", "backup-info",
  "backup-list", "clean-temp", "clear-cache", "health",
  "diagnostics", "report", "version", "ram-usage",
  "disk-usage"
];

function isOwner(ctx) {
  return (ctx.user?.id || ctx.author?.id) === OWNER_ID;
}

function shell(command, args) {
  try {
    return execFileSync(command, args, {
      encoding: "utf8",
      timeout: 5000,
      stdio: ["ignore", "pipe", "ignore"]
    }).trim();
  } catch {
    return "Not available on this VPS.";
  }
}

function bytes(value) {
  if (!Number.isFinite(value)) return "N/A";

  const units = ["B", "KB", "MB", "GB", "TB"];
  let index = 0;

  while (value >= 1024 && index < 4) {
    value /= 1024;
    index++;
  }

  return `${value.toFixed(2)} ${units[index]}`;
}

function getInfo(command) {
  const cpus = os.cpus() || [];
  const total = os.totalmem();
  const free = os.freemem();
  const used = total - free;
  const uptime = Math.floor(os.uptime());

  const info = {
    ping: () => `Pong! ${client.ws.ping} ms`,

    status: () =>
      `Bot: Online\nHost: ${os.hostname()}\nOS: ${os.type()} ${os.release()}\nUptime: ${uptime}s\nRAM: ${bytes(used)} / ${bytes(total)}\nCPU Cores: ${cpus.length}`,

    botinfo: () =>
      `Bot: ${client.user.tag}\nID: ${client.user.id}\nPrefix: ${PREFIX}\nNode: ${process.version}`,

    uptime: () => shell("uptime", ["-p"]),

    host: () => os.hostname(),

    hostname: () => os.hostname(),

    os: () => `${os.type()} ${os.release()}`,

    kernel: () => shell("uname", ["-r"]),

    arch: () => os.arch(),

    node: () => process.version,

    platform: () => process.platform,

    cpu: () =>
      `CPU: ${cpus[0]?.model || "Unknown"}\nCores: ${cpus.length}\nLoad: ${os.loadavg().join(" / ")}`,

    "cpu-cores": () => `${cpus.length} CPU cores`,

    "cpu-model": () => cpus[0]?.model || "Unknown",

    load: () => os.loadavg().join(" / "),

    ram: () =>
      `Used: ${bytes(used)} / ${bytes(total)}\nFree: ${bytes(free)}`,

    memory: () =>
      `Total: ${bytes(total)}\nUsed: ${bytes(used)}\nFree: ${bytes(free)}`,

    swap: () => shell("free", ["-h"]),

    disk: () => shell("df", ["-hT"]),

    "disk-root": () => shell("df", ["-h", "/"]),

    storage: () => shell("df", ["-h"]),

    network: () =>
      Object.entries(os.networkInterfaces())
        .map(([name, addresses]) =>
          `${name}: ${(addresses || [])
            .filter(x => !x.internal)
            .map(x => x.address)
            .join(", ")}`
        ).join("\n"),

    interfaces: () => Object.keys(os.networkInterfaces()).join(", "),

    "ip-info": () => shell("hostname", ["-I"]),

    dns: () => shell("cat", ["/etc/resolv.conf"]),

    gateway: () => shell("ip", ["route"]),

    processes: () => shell("ps", ["-eo", "pid,comm,%cpu,%mem"]),

    "process-count": () =>
      shell("sh", ["-c", "ps -e --no-headers | wc -l"]),

    "top-memory": () =>
      shell("ps", ["-eo", "pid,comm,%mem", "--sort=-%mem"]),

    "top-cpu": () =>
      shell("ps", ["-eo", "pid,comm,%cpu", "--sort=-%cpu"]),

    users: () => shell("who", []),

    whoami: () => shell("id", ["-un"]),

    home: () => os.homedir(),

    cwd: () => process.cwd(),

    date: () => new Date().toString(),

    timezone: () =>
      Intl.DateTimeFormat().resolvedOptions().timeZone,

    "env-info": () =>
      `Node: ${process.version}\nUser: ${os.userInfo().username}`,

    runtime: () =>
      `Node: ${process.version}\nPID: ${process.pid}\nUptime: ${Math.floor(process.uptime())}s`,

    "system-info": () =>
      `${os.type()} ${os.release()}\n${os.hostname()}\n${os.arch()}\nCPU: ${cpus.length}\nRAM: ${bytes(total)}`,

    hardware: () =>
      `CPU: ${cpus[0]?.model || "Unknown"}\nRAM: ${bytes(total)}`,

    temperature: () => shell("sensors", []),

    battery: () => shell("upower", ["-e"]),

    mounts: () => shell("findmnt", []),

    filesystem: () => shell("df", ["-T"]),

    inode: () => shell("df", ["-i"]),

    "open-files": () =>
      shell("sh", ["-c", `ls /proc/${process.pid}/fd | wc -l`]),

    limits: () => shell("ulimit", ["-a"]),

    ports: () => shell("ss", ["-tuln"]),

    "listening-ports": () => shell("ss", ["-lntup"]),

    routes: () => shell("ip", ["route"]),

    "ping-host": () => "Use the HTTP connectivity check.",

    "trace-status": () => shell("ip", ["route", "get", "1.1.1.1"]),

    "http-check": () =>
      "Run curl -I https://example.com in your VPS terminal.",

    "ssl-check": () =>
      "Use openssl s_client to inspect a website certificate.",

    "dns-check": () => shell("getent", ["hosts", "discord.com"]),

    "git-status": () => shell("git", ["-C", APP_DIR, "status", "--short"]),

    "repo-info": () => shell("git", ["-C", APP_DIR, "remote", "-v"]),

    "bot-version": () => "ALOOZ VPS Deploy Bot v1.0.0",

    version: () => "ALOOZ VPS Deploy Bot v1.0.0",

    "discord-ping": () => `${client.ws.ping} ms`,

    guilds: () => `${client.guilds.cache.size} servers`,

    members: () =>
      `${client.guilds.cache.reduce((n, g) => n + (g.memberCount || 0), 0)} members`,

    channels: () => `${client.channels.cache.size} channels`,

    "invite-info": () => "Check your Discord server settings.",

    permissions: () => "Sensitive commands are owner-only.",

    prefix: () => `Current prefix: ${PREFIX}`,

    "set-prefix": () => "Edit PREFIX in .env to change it.",

    "service-status": () =>
      shell("systemctl", ["--user", "is-active", "alooz-vps-bot.service"]),

    "service-list": () =>
      shell("systemctl", ["--user", "list-units", "--type=service", "--no-pager"]),

    "bot-logs": () =>
      shell("journalctl", ["--user", "-u", "alooz-vps-bot.service", "-n", "30", "--no-pager"]),

    "backup-info": () =>
      `Configuration: ${fs.existsSync(path.join(APP_DIR, ".env")) ? "Present" : "Missing"}`,

    "backup-list": () => "No automatic backup archive configured.",

    "clean-temp": () => "Temporary cleanup disabled for safety.",

    "clear-cache": () => "No application cache configured.",

    health: () =>
      `Bot: ${client.isReady() ? "Online" : "Starting"}\nMemory: ${bytes(process.memoryUsage().rss)}`,

    diagnostics: () =>
      `Node: ${process.version}\nPlatform: ${process.platform}\nPID: ${process.pid}`,

    report: () =>
      `ALOOZ VPS REPORT\nHost: ${os.hostname()}\nOS: ${os.type()} ${os.release()}\nCPU: ${cpus.length}\nRAM: ${bytes(used)} / ${bytes(total)}\n\n${shell("df", ["-h", "/"])}`,

    "ram-usage": () =>
      `${bytes(used)} / ${bytes(total)}`,

    "disk-usage": () => shell("df", ["-h", "/"])
  };

  return info[command] ? info[command]() : "Command unavailable.";
}

async function sendReply(ctx, message) {
  const content = String(message).slice(0, 1900);

  if (ctx.isChatInputCommand?.()) {
    return ctx.reply({
      content,
      ephemeral: true
    });
  }

  return ctx.reply(content);
}

async function runCommand(command, ctx) {
  if (!COMMANDS.includes(command)) {
    return sendReply(ctx, "Unknown command. Use help.");
  }

  const ownerCommands = [
    "restartbot",
    "updatebot",
    "set-prefix"
  ];

  if (ownerCommands.includes(command) && !isOwner(ctx)) {
    return sendReply(ctx, "⛔ Owner only command.");
  }

  if (command === "help") {
    return sendReply(
      ctx,
      `**ALOOZ HOSTING VPS COMMANDS**\n\n${COMMANDS.map(x => `\`${PREFIX}${x}\``).join(" • ")}`
    );
  }

  if (command === "restartbot") {
    await sendReply(ctx, "♻️ Restarting bot...");
    setTimeout(() => process.exit(0), 700);
    return;
  }

  if (command === "updatebot") {
    const result = shell("git", ["-C", APP_DIR, "pull", "--ff-only"]);
    await sendReply(ctx, result || "Update command completed.");
    if (!result.includes("Not available")) {
      setTimeout(() => process.exit(0), 900);
    }
    return;
  }

  return sendReply(ctx, getInfo(command));
}

// SLASH COMMANDS

const slashCommands = COMMANDS.map(name =>
  new SlashCommandBuilder()
    .setName(name)
    .setDescription(`${name.replaceAll("-", " ")} information`.slice(0, 100))
);

async function registerCommands() {
  const rest = new REST({ version: "10" }).setToken(TOKEN);

  await rest.put(
    Routes.applicationCommands(client.user.id),
    {
      body: slashCommands.map(command => command.toJSON())
    }
  );
}

// BOT READY

client.once("ready", async () => {
  console.log("--------------------------------");
  console.log("     ALOOZ HOSTING BOT");
  console.log("--------------------------------");
  console.log(`Logged in: ${client.user.tag}`);

  try {
    await registerCommands();
    console.log(`${COMMANDS.length} slash commands registered.`);
  } catch (error) {
    console.error("Slash registration error:", error.message);
  }
});

// SLASH HANDLER

client.on("interactionCreate", async interaction => {
  if (!interaction.isChatInputCommand()) return;

  await runCommand(interaction.commandName, interaction);
});

// PREFIX HANDLER

client.on("messageCreate", async message => {
  if (message.author.bot) return;

  if (!message.content.startsWith(PREFIX)) return;

  const [command] = message.content
    .slice(PREFIX.length)
    .trim()
    .split(/\s+/);

  if (!command) return;

  await runCommand(command.toLowerCase(), message);
});

// LOGIN

client.login(TOKEN).catch(error => {
  console.error("Discord login failed:", error.message);
  process.exit(1);
});