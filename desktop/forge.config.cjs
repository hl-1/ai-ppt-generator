const path = require('node:path')
const fs = require('node:fs/promises')
const { serviceURL } = require('./main/policy.cjs')
const releaseOrigin = process.env.AIPPT_RELEASE_ORIGIN
if (releaseOrigin) {
  serviceURL(releaseOrigin, false)
  for (const name of ['AIPPT_SIGN_IDENTITY', 'AIPPT_APPLE_API_KEY', 'AIPPT_APPLE_API_KEY_ID', 'AIPPT_APPLE_API_ISSUER']) {
    if (!process.env[name]) throw new Error(`发布构建缺少 ${name}`)
  }
}

module.exports = {
  hooks: {
    packageAfterCopy: async (_config, buildPath) => {
      if (releaseOrigin) await fs.writeFile(path.join(buildPath, 'service.json'), JSON.stringify({ channel: 'release', origin: releaseOrigin }))
    },
  },
  packagerConfig: {
    asar: true,
    appBundleId: 'com.aippt.workspace',
    appCategoryType: 'public.app-category.productivity',
    osxSign: process.env.AIPPT_SIGN_IDENTITY ? {
      identity: process.env.AIPPT_SIGN_IDENTITY,
      hardenedRuntime: true,
      optionsForFile: () => ({ entitlements: path.join(__dirname, 'packaging/entitlements.plist') }),
    } : undefined,
    osxNotarize: process.env.AIPPT_APPLE_API_KEY ? {
      appleApiKey: process.env.AIPPT_APPLE_API_KEY,
      appleApiKeyId: process.env.AIPPT_APPLE_API_KEY_ID,
      appleApiIssuer: process.env.AIPPT_APPLE_API_ISSUER,
    } : undefined,
    extraResource: [path.join(__dirname, 'build/local-host'), path.join(__dirname, '../frontend/dist')],
    ignore: [/^\/out($|\/)/, /^\/build($|\/)/, /^\/tests($|\/)/, /^\/local-host($|\/)/, /^\/packaging($|\/)/],
    extendInfo: { LSMinimumSystemVersion: '14.0', NSHighResolutionCapable: true },
  },
  makers: [],
}
