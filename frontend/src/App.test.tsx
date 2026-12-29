import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, vi } from 'vitest'

const apiMock = vi.hoisted(() => ({
  getModelConfig: vi.fn().mockResolvedValue({ configured: false, base_url: '', model: '', source: 'none' }),
  listKnowledgeBases: vi.fn(),
  createKnowledgeBase: vi.fn(),
  listDocuments: vi.fn(),
  uploadDocument: vi.fn(),
  retryDocument: vi.fn(),
  indexDocument: vi.fn(),
  deleteDocument: vi.fn(),
  indexStatus: vi.fn(),
  listSessions: vi.fn(),
  listMessages: vi.fn(),
}))
const streamAnswerMock = vi.hoisted(() => vi.fn())

vi.mock('./api', () => ({ api: apiMock, streamAnswer: streamAnswerMock }))

import App from './App'
import type { DocumentItem } from './api'
import { readFileSync } from 'node:fs'

function configureKnowledgeBase(documents: DocumentItem[] = []) {
  apiMock.listKnowledgeBases.mockResolvedValue([{ id: 'kb-1', name: '验收知识库', document_count: 1 }])
  apiMock.listDocuments.mockResolvedValue(documents)
  apiMock.indexStatus.mockResolvedValue({ status: 'completed', embedding_model: 'fake-e5', last_indexed_at: null })
  apiMock.listSessions.mockResolvedValue([])
}

async function askQuestion() {
  fireEvent.change(await screen.findByRole('textbox', { name: '问题' }), { target: { value: '状态如何保存？' } })
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '提问' }))
  })
}

function mockDialog() {
  const prototype = HTMLDialogElement.prototype
  const saved = Object.getOwnPropertyDescriptors(prototype)
  prototype.showModal = function () { this.open = true }
  prototype.close = function () { this.open = false }
  return () => {
    for (const key of ['showModal', 'close'] as const) {
      if (saved[key]) Object.defineProperty(prototype, key, saved[key])
      else Reflect.deleteProperty(prototype, key)
    }
  }
}

describe('App', () => {
  afterEach(() => vi.clearAllMocks())

  it('keeps asking and changing the source limit available when storage is blocked', async () => {
    configureKnowledgeBase()
    const blocked = () => { throw new DOMException('Storage blocked', 'SecurityError') }
    const read = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked)
    const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(blocked)
    const restore = mockDialog()
    try {
      render(<App />)
      expect(await screen.findByText(/最多 5 个来源/)).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: '模型设置' }))
      fireEvent.change(screen.getByLabelText('每次问答使用的来源数'), { target: { value: '3' } })
      expect(screen.getByText(/仅在当前页面生效/)).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: '关闭' }))
      streamAnswerMock.mockResolvedValueOnce(undefined)
      await askQuestion()
      expect(streamAnswerMock.mock.calls[0][1].top_k).toBe(3)
    } finally {
      read.mockRestore()
      write.mockRestore()
      restore()
    }
  })

  it('keeps documents available when history fails and retries the failed load', async () => {
    configureKnowledgeBase([{ id: 'a', original_filename: 'a.md', size_bytes: 10, status: 'queued', task: { status: 'queued', error_message: null } }])
    apiMock.listSessions.mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce([{ id: 's', title: '已恢复的会话', message_count: 2 }])
    render(<App />)
    expect(await screen.findByRole('alert')).toHaveTextContent('历史记录加载失败')
    expect(screen.getByText('a.md')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新加载' }))
    expect(await screen.findByText('已恢复的会话')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('does not let a late initial response erase a newly saved session', async () => {
    configureKnowledgeBase()
    let resolve!: (items: unknown[]) => void
    apiMock.listSessions.mockImplementationOnce(() => new Promise(done => { resolve = done }))
      .mockResolvedValueOnce([{ id: 's', title: '最新会话', message_count: 2 }])
    streamAnswerMock.mockImplementationOnce(async (_kb, _payload, onEvent) => {
      onEvent({ event: 'delta', data: { text: '回答' } })
      onEvent({ event: 'done', data: { session_id: 's', citation_labels: [] } })
    })
    render(<App />)
    await waitFor(() => expect(apiMock.listSessions).toHaveBeenCalledOnce())
    expect(screen.queryByText(/还没有资料/)).toBeNull()
    await askQuestion()
    await act(async () => resolve([]))
    fireEvent.click(screen.getByRole('button', { name: '历史记录' }))
    expect(await screen.findByText('最新会话')).toBeInTheDocument()
  })

  it('submits with Ctrl+Enter outside composition and never auto-loads model images', async () => {
    configureKnowledgeBase()
    streamAnswerMock.mockImplementationOnce(async (_kb, _payload, onEvent) => {
      onEvent({ event: 'sources', data: { sources: [{ label: 'S1', original_filename: 'a.md' }] } })
      onEvent({ event: 'delta', data: { text: '**依据 [S1]** ![示例图](https://example.invalid/pixel)' } })
      onEvent({ event: 'done', data: { session_id: 's', citation_labels: ['S1'] } })
    })
    localStorage.setItem('evidence-rag-top-k', '99')
    render(<App />)
    localStorage.removeItem('evidence-rag-top-k')
    const input = screen.getByRole('textbox', { name: '问题' })
    await waitFor(() => expect(input).toBeEnabled())
    fireEvent.change(input, { target: { value: '问题' } })
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true, isComposing: true })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(streamAnswerMock).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true })
    expect(await screen.findByRole('button', { name: '[S1]' })).toBeInTheDocument()
    expect(streamAnswerMock.mock.calls[0][1].top_k).toBe(5)
    expect(screen.getByText('示例图')).toBeInTheDocument()
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('counts failed documents as processed but never as successful', async () => {
    configureKnowledgeBase(['a', 'b'].map(id => ({
      id, original_filename: id + '.md', size_bytes: 1, status: 'queued', task: { status: 'queued', error_message: null },
    })))
    apiMock.indexDocument.mockRejectedValueOnce(new Error('解析失败')).mockResolvedValueOnce({})
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: '全部开始索引（2）' }))
    expect(await screen.findByText('索引成功 1 / 2')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveValue(2)
    expect(screen.getByText(/a.md：解析失败/)).toBeInTheDocument()
  })

  it('keeps an oversized question editable without starting a stream', async () => {
    configureKnowledgeBase()
    render(<App />)
    const input = await screen.findByRole('textbox', { name: '问题' })
    await waitFor(() => expect(input).toBeEnabled())
    const draft = '问'.repeat(4001)
    fireEvent.change(input, { target: { value: draft } })
    fireEvent.click(screen.getByRole('button', { name: '提问' }))
    expect(await screen.findByText(/问题不能超过 4000/)).toBeInTheDocument()
    expect(input).toHaveValue(draft)
    expect(streamAnswerMock).not.toHaveBeenCalled()
  })

  it('shows the ready index status in Chinese', async () => {
    configureKnowledgeBase()
    apiMock.indexStatus.mockResolvedValue({ status: 'ready', embedding_model: 'fake-e5', last_indexed_at: null })
    render(<App />)

    expect(await screen.findByText('已就绪')).toBeInTheDocument()
    expect(screen.queryByText('ready')).not.toBeInTheDocument()
  })

  it('keeps history titles readable before and after selecting a session', async () => {
    configureKnowledgeBase()
    apiMock.listSessions.mockResolvedValue([{ id: 'session-1', title: '状态如何保存？', message_count: 2 }])
    apiMock.listMessages.mockResolvedValue([])
    const style = document.createElement('style')
    style.textContent = readFileSync('src/styles.css', 'utf8')
    document.head.append(style)
    try {
      render(<App />)
      fireEvent.click(screen.getByRole('button', { name: '历史记录' }))
      const session = await screen.findByRole('button', { name: /状态如何保存/ })
      expect(getComputedStyle(session).color).toBe('rgb(49, 48, 46)')
      fireEvent.click(session)
      await waitFor(() => expect(session).toHaveClass('session-active'))
      expect(getComputedStyle(session).color).toBe('rgb(49, 48, 46)')
      expect(getComputedStyle(session).backgroundColor).toBe('rgb(241, 240, 238)')
    } finally {
      style.remove()
    }
  })

  it('renders the Chinese workbench navigation and document workflow', async () => {
    configureKnowledgeBase()
    render(<App />)

    expect(screen.getByRole('heading', { name: '可信知识库工作台' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '新建知识库' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: '文档与索引' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '历史记录' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '模型设置' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '检索与问答' })).toHaveAttribute('aria-current', 'page')
    expect(await screen.findByRole('button', { name: /验收知识库/ })).toHaveAttribute('aria-pressed', 'true')
    await waitFor(() => expect(apiMock.listKnowledgeBases).toHaveBeenCalledOnce())
  })

  it('renders assistant Markdown as semantic bold and code elements', async () => {
    configureKnowledgeBase()
    streamAnswerMock.mockImplementation(async (_knowledgeBaseId, _payload, onEvent) => {
      onEvent({ event: 'sources', data: { sources: [{ label: 'S1', original_filename: 'state.md', locator: null, quoted_text: 'State persistence stores checkpoints.' }] } })
      onEvent({ event: 'delta', data: { text: '根据 [S1]，`schedule` 节点只有在**学生请求手动检查（manual check）**时才会进入 `review`。' } })
      onEvent({ event: 'done', data: { citation_labels: ['S1'], session_id: 'session-1' } })
    })
    render(<App />)

    await askQuestion()

    expect(await screen.findByText('学生请求手动检查（manual check）', { selector: 'strong' })).toBeInTheDocument()
    expect(screen.getByText('schedule', { selector: 'code' })).toBeInTheDocument()
  })

  it('only displays sources cited by the completed answer', async () => {
    configureKnowledgeBase()
    streamAnswerMock.mockImplementation(async (_knowledgeBaseId, _payload, onEvent) => {
      onEvent({ event: 'sources', data: { sources: [
        { label: 'S1', original_filename: 'state.md', locator: null, quoted_text: 'State persistence stores checkpoints.' },
        { label: 'S2', original_filename: 'unrelated.md', locator: null, quoted_text: 'Unrelated text.' },
      ] } })
      onEvent({ event: 'delta', data: { text: 'State is saved as checkpoints. [S1]' } })
      onEvent({ event: 'done', data: { citation_labels: ['S1'], session_id: 'session-1' } })
    })
    render(<App />)

    await askQuestion()

    expect(await screen.findByText(/\[S1\] state\.md/)).toBeInTheDocument()
    expect(screen.queryByText(/\[S2\] unrelated\.md/)).not.toBeInTheDocument()
    const restore = mockDialog()
    try {
      fireEvent.click(screen.getByRole('button', { name: '[S1]' }))
      expect(screen.getByRole('dialog', { name: '引用快照' })).toHaveTextContent('State persistence stores checkpoints.')
      fireEvent.click(screen.getByRole('button', { name: '关闭' }))
      expect(screen.queryByRole('dialog')).toBeNull()
      fireEvent.click(screen.getByRole('button', { name: /新提问/ }))
      expect(screen.queryByText(/state\.md/)).toBeNull()
    } finally {
      restore()
    }
  })

  it('shows real SSE progress in order with the available snippet count', async () => {
    configureKnowledgeBase()
    streamAnswerMock.mockImplementation(async (_knowledgeBaseId, _payload, onEvent) => {
      onEvent({ event: 'progress', data: { stage: 'retrieving', message: '正在检索知识库' } })
      onEvent({ event: 'progress', data: { stage: 'retrieved', message: '已找到 2 条可用资料片段', count: 2, count_scope: '通过筛选的片段数，不是去重后的文档数。' } })
      onEvent({ event: 'progress', data: { stage: 'generating', message: '正在生成回答' } })
      onEvent({ event: 'progress', data: { stage: 'validating', message: '正在校验引用来源' } })
      onEvent({ event: 'progress', data: { stage: 'validated', message: '校验完成' } })
      onEvent({ event: 'sources', data: { sources: [{ label: 'S1', original_filename: 'state.md', locator: null, quoted_text: 'State persistence stores checkpoints.' }] } })
      onEvent({ event: 'delta', data: { text: 'State is saved as checkpoints. [S1]' } })
      onEvent({ event: 'done', data: { citation_labels: ['S1'], session_id: 'session-1' } })
    })
    render(<App />)

    await askQuestion()

    const progress = screen.getByRole('list', { name: '问答进度' })
    expect(Array.from(progress.querySelectorAll('li')).map((item) => item.textContent?.split('通过')[0])).toEqual([
      '正在检索知识库', '已找到 2 条可用资料片段', '正在生成回答', '正在校验引用来源', '校验完成',
    ])
    expect(progress).toHaveTextContent('不是去重后的文档数')
    expect(await screen.findByText(/State is saved as checkpoints/)).toBeInTheDocument()
  })

  it('cancels without showing buffered draft and allows a clean retry', async () => {
    configureKnowledgeBase()
    streamAnswerMock
      .mockImplementationOnce((_knowledgeBaseId, _payload, onEvent, signal: AbortSignal) => new Promise((_resolve, reject) => {
        onEvent({ event: 'progress', data: { stage: 'retrieving', message: '正在检索知识库' } })
        onEvent({ event: 'progress', data: { stage: 'retrieved', message: '已找到 1 条可用资料片段', count: 1, count_scope: '按片段计数。' } })
        onEvent({ event: 'progress', data: { stage: 'generating', message: '正在生成回答' } })
        onEvent({ event: 'sources', data: { sources: [{ label: 'S1', original_filename: 'state.md', locator: null, quoted_text: 'State persistence stores checkpoints.' }] } })
        onEvent({ event: 'delta', data: { text: 'secret draft [S1]' } })
        signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
      }))
      .mockImplementationOnce(async (_knowledgeBaseId, _payload, onEvent) => {
        onEvent({ event: 'progress', data: { stage: 'retrieving', message: '正在检索知识库' } })
        onEvent({ event: 'progress', data: { stage: 'retrieved', message: '已找到 1 条可用资料片段', count: 1, count_scope: '按片段计数。' } })
        onEvent({ event: 'progress', data: { stage: 'generating', message: '正在生成回答' } })
        onEvent({ event: 'progress', data: { stage: 'validating', message: '正在校验引用来源' } })
        onEvent({ event: 'progress', data: { stage: 'validated', message: '校验完成' } })
        onEvent({ event: 'sources', data: { sources: [{ label: 'S1', original_filename: 'state.md', locator: null, quoted_text: 'State persistence stores checkpoints.' }] } })
        onEvent({ event: 'delta', data: { text: 'State is saved as checkpoints. [S1]' } })
        onEvent({ event: 'done', data: { citation_labels: ['S1'], session_id: 'session-2' } })
      })
    render(<App />)

    fireEvent.change(await screen.findByRole('textbox', { name: '问题' }), { target: { value: '状态如何保存？' } })
    fireEvent.click(screen.getByRole('button', { name: '提问' }))

    expect(await screen.findByText('正在生成回答')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '模型设置' })).toBeDisabled()
    expect(screen.queryByText(/secret draft/)).not.toBeInTheDocument()
    const cancel = screen.getByRole('button', { name: '取消' })
    fireEvent.click(cancel)
    expect(await screen.findByText('本次问答已取消，可以重新提问。')).toBeInTheDocument()
    expect(screen.queryByText(/secret draft/)).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: '问题' })).toHaveValue('状态如何保存？')
    expect(screen.getByRole('button', { name: '提问' })).not.toBe(cancel)
    expect(streamAnswerMock).toHaveBeenCalledTimes(1)
    expect(document.querySelectorAll('.message')).toHaveLength(0)

    const submit = screen.getByRole('button', { name: '提问' })
    await waitFor(() => expect(submit).toBeEnabled())
    fireEvent.click(submit)
    expect(streamAnswerMock).toHaveBeenCalledTimes(2)
    await waitFor(() => expect(document.querySelector('.message.assistant')?.textContent).toContain('State is saved as checkpoints'))
    await waitFor(() => expect(screen.queryByRole('button', { name: '取消' })).not.toBeInTheDocument())
    expect(screen.queryByText(/secret draft/)).not.toBeInTheDocument()
    expect(screen.getByRole('list', { name: '问答进度' })).toHaveTextContent('校验完成')
  })

  it('clears the active stage and keeps the question available after a server error', async () => {
    configureKnowledgeBase()
    streamAnswerMock.mockImplementation(async (_knowledgeBaseId, _payload, onEvent) => {
      onEvent({ event: 'progress', data: { stage: 'retrieving', message: '正在检索知识库' } })
      onEvent({ event: 'progress', data: { stage: 'retrieved', message: '已找到 1 条可用资料片段', count: 1, count_scope: '按片段计数。' } })
      onEvent({ event: 'progress', data: { stage: 'generating', message: '正在生成回答' } })
      onEvent({ event: 'error', data: { message: '模型服务暂时不可用，请检查本地配置后重试。' } })
    })
    render(<App />)

    await askQuestion()

    expect(await screen.findByText('模型服务暂时不可用，请检查本地配置后重试。')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '取消' })).not.toBeInTheDocument()
    expect(screen.queryByText(/State is saved/)).not.toBeInTheDocument()
    expect(screen.getByRole('list', { name: '问答进度' })).toHaveTextContent('问答失败，未保存回答')
    expect(screen.getByRole('textbox', { name: '问题' })).toHaveValue('状态如何保存？')
  })

  it('uploads every file selected in the document picker', async () => {
    configureKnowledgeBase()
    apiMock.uploadDocument.mockResolvedValue({})
    render(<App />)
    await waitFor(() => expect(apiMock.listDocuments).toHaveBeenCalledWith('kb-1'))

    const first = new File(['first'], 'first.md', { type: 'text/markdown' })
    const second = new File(['second'], 'second.md', { type: 'text/markdown' })
    await act(async () => {
      fireEvent.change(await screen.findByLabelText('上传资料（可多选）'), { target: { files: [first, second] } })
    })

    await waitFor(() => expect(apiMock.uploadDocument).toHaveBeenCalledTimes(2))
    expect(apiMock.uploadDocument).toHaveBeenNthCalledWith(1, 'kb-1', first)
    expect(apiMock.uploadDocument).toHaveBeenNthCalledWith(2, 'kb-1', second)
  })

  it('indexes only documents that are waiting or failed when indexing all', async () => {
    configureKnowledgeBase([
      { id: 'queued', original_filename: 'queued.md', size_bytes: 100, status: 'queued', task: { status: 'queued', error_message: null } },
      { id: 'failed', original_filename: 'failed.md', size_bytes: 100, status: 'failed', task: { status: 'failed', error_message: '解析失败' } },
      { id: 'completed', original_filename: 'completed.md', size_bytes: 100, status: 'completed', task: { status: 'completed', error_message: null } },
    ])
    apiMock.indexDocument.mockResolvedValue({})
    render(<App />)
    await waitFor(() => expect(apiMock.listDocuments).toHaveBeenCalledWith('kb-1'))

    await act(async () => {
      fireEvent.click(await screen.findByRole('button', { name: '全部开始索引（2）' }))
    })

    await waitFor(() => expect(apiMock.indexDocument).toHaveBeenCalledTimes(2))
    expect(apiMock.indexDocument).toHaveBeenNthCalledWith(1, 'kb-1', 'queued')
    expect(apiMock.retryDocument).toHaveBeenCalledExactlyOnceWith('kb-1', 'failed')
    expect(apiMock.indexDocument).toHaveBeenNthCalledWith(2, 'kb-1', 'failed')
    expect(apiMock.indexDocument).not.toHaveBeenCalledWith('kb-1', 'completed')
  })

  it('shows document-level progress while a batch index request is still running', async () => {
    configureKnowledgeBase([
      { id: 'first', original_filename: 'first.md', size_bytes: 100, status: 'queued', task: { status: 'queued', error_message: null } },
      { id: 'second', original_filename: 'second.md', size_bytes: 100, status: 'queued', task: { status: 'queued', error_message: null } },
    ])
    apiMock.indexDocument.mockImplementationOnce(() => new Promise(() => undefined))
    render(<App />)
    await waitFor(() => expect(apiMock.listDocuments).toHaveBeenCalledWith('kb-1'))

    fireEvent.click(await screen.findByRole('button', { name: '全部开始索引（2）' }))

    expect(await screen.findByText('正在索引 0 / 2（0%）')).toBeInTheDocument()
    expect(screen.getByText('当前：first.md')).toBeInTheDocument()
    expect(screen.getByRole('progressbar', { name: '索引进度' })).toHaveValue(0)
  })

})
