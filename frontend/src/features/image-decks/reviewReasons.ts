export function reviewReasons(messages: string[]) {
  return [...new Set(messages.flatMap((message) => message
    .replace(/^已有样张审核未通过，请修改或重新生成样张[：:]/, '')
    .split(/[；\n]+/)
    .map((reason) => reason
      .replace(/^必须修复[｜|]/, '')
      .replace(/[。 ]*(?:负责人|验收条件)[：:][\s\S]*$/, '')
      .replace(/沿用既有来源校验的未通过状态[，,]?/, '')
      .split('。')[0]
      .trim())
    .filter((reason) => reason && !/^(?:负责人|验收条件|上述信息|无需|建议|修复建议)[：:， ]?/.test(reason))))]
}
