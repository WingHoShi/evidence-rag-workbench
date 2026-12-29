import { afterEach, describe, expect, it, vi } from 'vitest'
import { streamAnswer } from './api'

describe('streamAnswer', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('shows a readable error for structured validation failures without echoing input', async () => {
    const response = Response.json({ detail: [{ msg: 'invalid', input: 'sensitive' }] }, { status: 422 })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response))
    await expect(streamAnswer('kb', { question: 'q', top_k: 0 }, vi.fn())).rejects.toThrow('请求参数无效，请检查输入。')
  })

  it('parses split SSE blocks and requires a terminal event', async () => {
    const encoder = new TextEncoder()
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode('event: progress\r\ndata: {"stage":"retr'))
        controller.enqueue(encoder.encode('ieving","message":"正在检索知识库"}\r\n\r'))
        controller.enqueue(encoder.encode('\nevent: done\r\ndata: {"citation_labels":[],"session_id":"session-1"}\r\n\r\n'))
        controller.close()
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))
    const received: string[] = []

    await streamAnswer('kb-1', { question: '状态如何保存？', top_k: 5 }, (event) => received.push(event.event))

    expect(received).toEqual(['progress', 'done'])
  })

  it('reports a disconnected stream that ends before done or error', async () => {
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('event: progress\ndata: {"stage":"retrieving","message":"正在检索知识库"}\n\n'))
        controller.close()
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))

    await expect(streamAnswer('kb-1', { question: '状态如何保存？', top_k: 5 }, () => undefined))
      .rejects.toThrow('问答连接已中断，请重试。')
  })

  it('propagates cancellation while reading the response body', async () => {
    const controller = new AbortController()
    vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      const signal = init?.signal as AbortSignal
      const body = new ReadableStream<Uint8Array>({
        start(stream) {
          signal.addEventListener('abort', () => stream.error(new DOMException('Aborted', 'AbortError')), { once: true })
        },
      })
      return Promise.resolve(new Response(body))
    }))

    const pending = streamAnswer('kb-1', { question: '状态如何保存？', top_k: 5 }, () => undefined, controller.signal)
    controller.abort()

    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
  })
})
