// Smoke test: joins the server, says hello, prints position, then quits.
// Usage: node src/hello.js   (reads MC_HOST / MC_PORT from the environment)
const mineflayer = require('mineflayer')

const bot = mineflayer.createBot({
  host: process.env.MC_HOST || 'localhost',
  port: Number(process.env.MC_PORT || 25565),
  username: 'CraftMindBot',
  auth: 'offline',
  version: '1.21.1'
})

bot.once('spawn', () => {
  bot.chat('hello')
  console.log('Spawned at', bot.entity.position, '| health', bot.health, '| game', bot.version)
  setTimeout(() => bot.quit(), 1000)
})
bot.on('kicked', (r) => { console.error('Kicked:', r); process.exit(1) })
bot.on('error', (e) => { console.error('Error:', e.message); process.exit(1) })
bot.on('end', () => process.exit(0))
