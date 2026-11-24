import { useEffect, useRef, useState } from 'react'
import type { ImageEditSelection, ImageSelection } from './api'

export function ImageDeckCanvas({ url, title, selecting, selections, onSelect, onRemove, disabled }: {
  url: string
  title: string
  selecting: boolean
  selections: ImageEditSelection[]
  onSelect: (value: ImageSelection) => void
  onRemove: (id: string) => void
  disabled: boolean
}) {
  const image = useRef<HTMLImageElement>(null)
  const [ratio, setRatio] = useState(16 / 9)
  const [size, setSize] = useState({ width: 0, height: 0 })
  useEffect(() => {
    const node = image.current
    if (!node) return
    const observer = new ResizeObserver(() => setSize({ width: node.clientWidth, height: node.clientHeight }))
    observer.observe(node)
    return () => observer.disconnect()
  }, [])
  const [start, setStart] = useState<{ x: number; y: number }>()
  const [draft, setDraft] = useState<ImageSelection>()
  const position = (event: React.PointerEvent<HTMLDivElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect()
    const width = Math.min(bounds.width, bounds.height * ratio)
    const height = width / ratio
    const left = bounds.left + (bounds.width - width) / 2
    const top = bounds.top + (bounds.height - height) / 2
    return {
      x: Math.max(0, Math.min(1, (event.clientX - left) / width)),
      y: Math.max(0, Math.min(1, (event.clientY - top) / height)),
    }
  }
  const selectionStyle = (value: ImageSelection) => {
    const width = Math.min(size.width, size.height * ratio)
    const height = width / ratio
    return { left: `calc(50% - ${width / 2}px + ${value.x * width}px)`,
      top: `calc(50% - ${height / 2}px + ${value.y * height}px)`,
      width: value.width * width, height: value.height * height }
  }
  return (
    <div className={`relative size-full ${selecting ? 'cursor-crosshair touch-none select-none' : ''}`}
      role={selecting ? 'region' : undefined} aria-label={selecting ? '拖动框选要修改的内容' : undefined}
      onPointerDown={(event) => {
        if (!selecting) return
        event.preventDefault()
        event.currentTarget.setPointerCapture(event.pointerId)
        setStart(position(event))
        setDraft(undefined)
      }}
      onPointerMove={(event) => {
        if (!selecting || !start) return
        const end = position(event)
        setDraft({ x: Math.min(start.x, end.x), y: Math.min(start.y, end.y),
          width: Math.abs(start.x - end.x), height: Math.abs(start.y - end.y) })
      }}
      onPointerUp={(event) => {
        if (!selecting || !start) return
        const end = position(event)
        const value = { x: Math.min(start.x, end.x), y: Math.min(start.y, end.y),
          width: Math.abs(start.x - end.x), height: Math.abs(start.y - end.y) }
        setStart(undefined)
        setDraft(undefined)
        if (value.width > .004 && value.height > .004) onSelect(value)
      }}
      onPointerCancel={() => { setStart(undefined); setDraft(undefined) }}>
      <img ref={image} src={url} alt={title} draggable={false} className="size-full object-contain"
        onLoad={(event) => setRatio(event.currentTarget.naturalWidth / event.currentTarget.naturalHeight)} />
      {selections.map((item, index) => <div key={item.id} className="pointer-events-none absolute border-2 border-accent bg-accent/10" style={selectionStyle(item.rect)}>
        <span className="absolute left-0 top-0 rounded-br bg-accent px-1.5 py-0.5 text-[10px] text-white">{index + 1}</span>
        <button type="button" disabled={disabled} aria-label={`移除选区 ${index + 1}`}
          onPointerDown={(event) => event.stopPropagation()}
          onClick={(event) => { event.stopPropagation(); onRemove(item.id) }}
          className="pointer-events-auto absolute -right-2 -top-2 grid size-5 place-items-center rounded-full bg-accent text-xs text-white disabled:opacity-40">×</button>
      </div>)}
      {draft && <div className="pointer-events-none absolute border-2 border-dashed border-accent bg-accent/10" style={selectionStyle(draft)} />}
    </div>
  )
}
