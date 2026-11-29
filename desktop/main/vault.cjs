const fs = require('node:fs/promises')
const path = require('node:path')

class Vault {
  constructor(root, safeStorage, service) {
    this.file = path.join(root, 'session.enc')
    this.safeStorage = safeStorage
    this.service = service
    this.token = null
    this.user = null
  }
  async load() {
    if (!this.safeStorage.isEncryptionAvailable()) return
    try {
      const value = JSON.parse(this.safeStorage.decryptString(await fs.readFile(this.file)))
      if (value.service === this.service && typeof value.token === 'string') {
        this.token = value.token
        this.user = value.user
      }
    } catch { /* Missing or invalid credentials require a normal login. */ }
  }
  async save(token, user) {
    if (typeof token !== 'string' || !token || !user?.id) throw new Error('登录响应无效')
    if (this.safeStorage.isEncryptionAvailable()) {
      const data = this.safeStorage.encryptString(JSON.stringify({ service: this.service, token, user }))
      await fs.mkdir(path.dirname(this.file), { recursive: true, mode: 0o700 })
      await fs.writeFile(this.file + '.tmp', data, { mode: 0o600 })
      await fs.rename(this.file + '.tmp', this.file)
    }
    this.token = token
    this.user = user
  }
  async clear() {
    this.token = null
    this.user = null
    await fs.rm(this.file, { force: true })
  }
}
module.exports = { Vault }
