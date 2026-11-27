export interface OutlineReviewHandle {
  confirm: () => Promise<void>
  regenerate: () => Promise<void>
}

export interface OutlineReviewStatus {
  busy: boolean
  confirming: boolean
  blockedReason: string | null
}

export const INITIAL_REVIEW_STATUS: OutlineReviewStatus = {
  busy: true,
  confirming: false,
  blockedReason: '正在准备方案…',
}
