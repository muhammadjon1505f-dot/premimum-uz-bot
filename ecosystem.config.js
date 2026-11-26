module.exports = {
  apps: [
    {
      name: "bot-cloner",
      script: "bot.py",
      interpreter: "python3",
      cwd: __dirname,
      instances: 1,
      autorestart: true,
      watch: false,
      max_memory_restart: "450M",
      env: {
        PYTHONUNBUFFERED: "1"
      }
    }
  ]
};
