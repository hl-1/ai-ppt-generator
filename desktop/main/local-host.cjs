const { spawn } = require('node:child_process')
const { randomUUID } = require('node:crypto')
const readline = require('node:readline')
const path = require('node:path')

class LocalHost {
  constructor({ packaged, resources, root, data }) {
    const executable = packaged ? path.join(resources, 'local-host/aippt-local-host/aippt-local-host') : path.join(root, 'backend/.venv/bin/python')
    const args = packaged ? ['--data', data] : ['-I', '-B', path.join(root, 'desktop/local-host/entry.py'), '--data', data]
    args.push('--protected-root', path.dirname(data))
    this.pending = new Map()
    this.process = spawn(executable, args, { stdio: ['pipe', 'pipe', 'pipe'], env: { PATH: '/usr/bin:/bin', LANG: 'en_US.UTF-8' }, cwd: '/', detached: false })
    // Never forward helper or environment contents to the application console.
    this.process.stderr.on('data', () => {})
    const reader = readline.createInterface({ input: this.process.stdout })
    reader.on('line', line => {
      try {
        if (line.length > 32 * 1024 * 1024) throw new Error('宿主响应过大')
        const message = JSON.parse(line)
        const pending = this.pending.get(message.id)
        if (!pending) return
        clearTimeout(pending.timer)
        this.pending.delete(message.id)
        if (message.error) pending.reject(new Error(message.error.message))
        else pending.resolve(message.value)
      } catch { this.close() }
    })
    const failed = () => {
      for (const entry of this.pending.values()) { clearTimeout(entry.timer); entry.reject(new Error('本地文件宿主已退出，请重启应用后核对恢复记录')) }
      this.pending.clear()
    }
    this.process.on('error', failed)
    this.process.on('exit', failed)
  }
  call(method, args = {}) {
    return new Promise((resolve, reject) => {
      if (this.process.exitCode !== null || this.process.killed) { reject(new Error('本地文件宿主不可用')); return }
      const id = randomUUID()
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error('本地请求超时，请检查恢复记录')) }, 150000)
      this.pending.set(id, { resolve, reject, timer })
      this.process.stdin.write(JSON.stringify({ id, method, args }) + '\n', error => {
        if (error) { clearTimeout(timer); this.pending.delete(id); reject(new Error('本地文件连接已中断')) }
      })
    })
  }
  async close() {
    if (!this.process.killed && this.process.exitCode === null) {
      await this.call('stop').catch(() => {})
      this.process.stdin.end()
    }
  }
}
module.exports = { LocalHost }
