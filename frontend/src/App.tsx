import { Children, FormEvent, memo, ReactNode, useRef, useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkCjkFriendly from 'remark-cjk-friendly/bidi'
import { api, ChatMessage, ChatSession, Citation, DocumentItem, IndexStatus, KnowledgeBase, streamAnswer } from './api'
import './styles.css'
import { Icon } from './Icon'
import ModelSettings from './ModelSettings'

type Page = 'workbench' | 'history' | 'documents'
type IndexProgress = { completed: number; total: number; currentFilename?: string; failures: number; active: boolean }
type ChatProgress = { stage: string; message: string; count_scope?: string }
const statusText: Record<string, string> = { queued: '等待索引', running: '正在索引', indexing: '正在索引', rebuilding: '正在重建', ready: '已就绪', completed: '已就绪', failed: '索引失败', not_indexed: '尚未索引' }
const canIndex = (doc: DocumentItem) => doc.status === 'queued' || doc.status === 'failed'

function Sheet({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return <dialog ref={ref} aria-label={title} onCancel={close}>
    <header><h2>{title}</h2><button onClick={close} aria-label="关闭">×</button></header>
    {children}
  </dialog>
}

const Answer = memo(function Answer({ message }: { message: ChatMessage }) {
  const citations = message.citations
  const [index, setIndex] = useState<number | null>(null)
  const current = index === null ? null : citations[index]
  const annotate = (children: ReactNode) => Children.map(children, child => {
    if (typeof child !== 'string') return child
    return child.split(/(\[S\d+\])/g).map((part, i) => {
      const source = citations.findIndex(item => part === '[' + item.label + ']')
      return source < 0 ? part : <button className="cite" key={i} onClick={() => setIndex(source)}>{part}</button>
    })
  })
  return <>
    <div className="message-content">
      <ReactMarkdown remarkPlugins={[remarkCjkFriendly]} components={{
        p: ({ children }) => <p>{annotate(children)}</p>,
        li: ({ children }) => <li>{annotate(children)}</li>,
        strong: ({ children }) => <strong>{annotate(children)}</strong>,
        img: ({ alt }) => <span>{alt || '图片未加载'}</span>,
      }}>{message.content}</ReactMarkdown>
    </div>
    {citations.length > 0 && <section className="citations" aria-label="回答引用">
    <small>引用来源 · {citations.length}</small>
    {citations.map((citation, i) => <button key={i} onClick={() => setIndex(i)}>
      <span>[{citation.label}] {citation.original_filename}</span>
      <small>{citation.locator || '文档片段'}　›</small>
    </button>)}
    {current && index !== null && <Sheet title="引用快照" close={() => setIndex(null)}>
      <div className="heading">
        <button disabled={!index} onClick={() => setIndex(index - 1)}>上一条</button>
        <small>{index + 1} / {citations.length}</small>
        <button disabled={index === citations.length - 1} onClick={() => setIndex(index + 1)}>下一条</button>
      </div>
      <h2>{current.original_filename}</h2>
      <p>{current.label} · {current.locator || '文档片段'}</p>
      <h3>回答引用的原文</h3><blockquote>{current.quoted_text}</blockquote>
    </Sheet>}
    </section>}
  </>
})

function App() {
  const [page, setPage] = useState<Page>('workbench')
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [search, setSearch] = useState('')
  const [modelConfigured, setModelConfigured] = useState<boolean | null>(null)
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBase[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [documents, setDocuments] = useState<DocumentItem[]>([])
  const [indexStatus, setIndexStatus] = useState<IndexStatus | null>(null)
  const [sessions, setSessions] = useState<ChatSession[]>([])
  const [activeSessionId, setActiveSessionId] = useState<string | undefined>()
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [name, setName] = useState('')
  const [question, setQuestion] = useState('')
  const [topK, setTopK] = useState(() => {
    try {
      const saved = Number(localStorage.getItem('evidence-rag-top-k'))
      return Number.isInteger(saved) && saved >= 1 && saved <= 5 ? saved : 5
    } catch { return 5 }
  })
  const [temporaryLimit, setTemporaryLimit] = useState(false)
  const [busy, setBusy] = useState(false)
  const [chatStreaming, setChatStreaming] = useState(false)
  const [chatProgress, setChatProgress] = useState<ChatProgress[]>([])
  const [notice, setNotice] = useState('')
  const [indexProgress, setIndexProgress] = useState<IndexProgress | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const contentRequest = useRef(0)
  const sessionRequest = useRef(0)
  const chatAbortController = useRef<AbortController | null>(null)
  useEffect(() => setSearch(''), [page, selectedId])
  const currentLibrary = useRef(selectedId)
  const activeKnowledgeBase = knowledgeBases.find((item) => item.id === selectedId)

  async function refreshKnowledgeBases(preferredId?: string) {
    const items = await api.listKnowledgeBases()
    setKnowledgeBases(items)
    const nextId = preferredId || currentLibrary.current
    setSelectedId(items.some(item => item.id === nextId) ? nextId : items[0]?.id || '')
    if (!items.length) setLoading(false)
  }
  async function refreshSessions(knowledgeBaseId: string) {
    const request = ++sessionRequest.current
    const items = await api.listSessions(knowledgeBaseId)
    if (currentLibrary.current === knowledgeBaseId && request === sessionRequest.current) setSessions(items)
  }
  async function refreshContent(knowledgeBaseId: string) {
    const request = ++contentRequest.current
    setLoading(true); setLoadError('')
    const [docs, index, history] = await Promise.allSettled([
      api.listDocuments(knowledgeBaseId), api.indexStatus(knowledgeBaseId), refreshSessions(knowledgeBaseId),
    ])
    if (currentLibrary.current !== knowledgeBaseId || request !== contentRequest.current) return
    if (docs.status === 'fulfilled') setDocuments(docs.value)
    if (index.status === 'fulfilled') setIndexStatus(index.value)
    const failed = ['文档', '索引状态', '历史记录'].filter((_, i) => [docs, index, history][i].status === 'rejected')
    if (failed.length) setLoadError(failed.join('、') + '加载失败')
    setLoading(false)
  }
  function loadLibraries() {
    setLoading(true); setLoadError('')
    void refreshKnowledgeBases().catch(() => { setLoading(false); setLoadError('知识库列表加载失败') })
  }
  useEffect(loadLibraries, [])
  useEffect(() => { void api.getModelConfig().then(value => setModelConfigured(value.configured)).catch(() => setNotice('无法读取模型配置，请到设置页检查。')) }, [])
  useEffect(() => {
    currentLibrary.current = selectedId
    setDocuments([]); setIndexStatus(null); setSessions([])
    if (!selectedId) { setMessages([]); setIndexProgress(null); return }
    setIndexProgress(null)
    setActiveSessionId(undefined); setMessages([])
    void refreshContent(selectedId)
  }, [selectedId])

  async function createKnowledgeBase(event: FormEvent) {
    event.preventDefault()
    try { setBusy(true); const created = await api.createKnowledgeBase(name); setName(''); setCreating(false); setPage('workbench'); await refreshKnowledgeBases(created.id); setNotice(`已创建知识库「${created.name}」`) } catch (error) { setNotice((error as Error).message) } finally { setBusy(false) }
  }
  async function upload(event: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files || [])
    if (!files.length || !selectedId) return
    const failures: string[] = []
    let uploaded = 0
    try {
      setBusy(true)
      for (const file of files) {
        try { await api.uploadDocument(selectedId, file); uploaded += 1 } catch (error) { failures.push(`${file.name}：${(error as Error).message}`) }
      }
      await refreshContent(selectedId); await refreshKnowledgeBases(selectedId)
      setNotice(failures.length ? `已上传 ${uploaded}/${files.length} 个文件；失败：${failures.join('；')}` : `已上传 ${uploaded} 个文件，请开始索引。`)
    } catch (error) { setNotice((error as Error).message) } finally { event.target.value = ''; setBusy(false) }
  }
  async function indexDocuments(items: DocumentItem[]) {
    if (!selectedId) return
    const failures: string[] = []
    let indexed = 0
    try {
      setBusy(true); setNotice('')
      for (const item of items) {
        const currentFilename = item.original_filename
        setIndexProgress({ completed: indexed + failures.length, total: items.length, currentFilename, failures: failures.length, active: true })
        try {
          if (item.status === 'failed') await api.retryDocument(selectedId, item.id)
          await api.indexDocument(selectedId, item.id)
          indexed += 1
        } catch (error) { failures.push(currentFilename + '：' + (error as Error).message) }
      }
      setIndexProgress({ completed: items.length, total: items.length, failures: failures.length, active: false })
      setNotice(failures.length ? `已完成 ${indexed}/${items.length} 个文件索引；失败：${failures.join('；')}` : items.length === 1 ? '索引完成，可以开始提问。' : `已完成 ${indexed} 个文件索引，可以开始提问。`)
      await refreshContent(selectedId)
    } finally { setBusy(false) }
  }
  async function removeDocument(documentId: string) {
    if (!selectedId || !window.confirm('删除只会移除项目数据目录中的副本和向量，确定继续吗？')) return
    try { setBusy(true); await api.deleteDocument(selectedId, documentId); await refreshContent(selectedId); await refreshKnowledgeBases(selectedId) } catch (error) { setNotice((error as Error).message) } finally { setBusy(false) }
  }
  async function openSession(sessionId: string) {
    if (!selectedId) return
    try { setBusy(true); setMessages(await api.listMessages(selectedId, sessionId)); setChatProgress([]); setNotice(''); setActiveSessionId(sessionId); setPage('history') } catch (error) { setNotice((error as Error).message) } finally { setBusy(false) }
  }
  async function ask(event: FormEvent) {
    event.preventDefault()
    if (!selectedId || busy || chatAbortController.current || !question.trim()) return
    const askedQuestion = question.trim(); let sources: Citation[] = []; let answer = ''
    if ([...askedQuestion].length > 4000) {
      setNotice('问题不能超过 4000 个字符，请精简后再提问。')
      return
    }
    const controller = new AbortController()
    chatAbortController.current = controller
    try {
      setBusy(true); setChatStreaming(true); setChatProgress([]); setNotice('')
      await streamAnswer(selectedId, { question: askedQuestion, top_k: topK, session_id: activeSessionId }, (event) => {
        if (event.event === 'progress') setChatProgress((current) => [...current, event.data])
        if (event.event === 'sources') sources = event.data.sources
        if (event.event === 'delta') answer += event.data.text
        if (event.event === 'done') {
          const citedSources = sources.filter((source) => event.data.citation_labels.includes(source.label))
          setActiveSessionId(event.data.session_id)
          setMessages((current) => [...current, { role: 'user', content: askedQuestion, citations: [] }, { role: 'assistant', content: answer, citations: citedSources }])
          setQuestion(''); setPage('workbench'); setNotice('回答已保存到本地历史。')
          void refreshSessions(selectedId).catch(() => {
            if (currentLibrary.current === selectedId) setLoadError('历史记录刷新失败')
          })
        }
        if (event.event === 'refusal') setNotice(event.data.reason)
        if (event.event === 'error') {
          setNotice(event.data.message)
          setChatProgress((current) => [...current, { stage: 'failed', message: '问答失败，未保存回答' }])
        }
      }, controller.signal)
    } catch (error) {
      if (controller.signal.aborted) {
        setChatProgress([{ stage: 'cancelled', message: '已停止接收回答' }])
        setNotice('本次问答已取消，可以重新提问。')
      } else {
        const message = (error as Error).message
        setChatProgress((current) => [...current, { stage: 'disconnected', message: '未收到完整回答，请先检查历史记录再重试' }])
        setNotice(message)
      }
    } finally {
      if (chatAbortController.current === controller) chatAbortController.current = null
      setChatStreaming(false); setBusy(false)
    }
  }
  function cancelChat() { chatAbortController.current?.abort() }
  function updateTopK(value: number) {
    setTopK(value)
    try {
      localStorage.setItem('evidence-rag-top-k', String(value))
      setTemporaryLimit(false)
    } catch { setTemporaryLimit(true) }
  }
  const indexableDocuments = documents.filter(canIndex)
  const indexProgressText = indexProgress && (indexProgress.active ? `正在索引 ${indexProgress.completed} / ${indexProgress.total}（${Math.round(indexProgress.completed / indexProgress.total * 100)}%）` : `索引成功 ${indexProgress.completed - indexProgress.failures} / ${indexProgress.total}`)

  const lastAnswer = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (messages.length) lastAnswer.current?.lastElementChild?.previousElementSibling?.scrollIntoView?.({ block: 'start' })
  }, [messages])
  const messageView = <div ref={lastAnswer} className="messages">
    {messages.map((message, index) => <article className={`message ${message.role}`} key={message.id ?? index}>
      {message.role === 'assistant' ? <Answer message={message} /> : <p>{message.content}</p>}
    </article>)}
  </div>
  const conversation = Boolean(activeSessionId) && (page === 'workbench' || page === 'history')
  const home = page === 'workbench' && !conversation
  const matches = (value: string) => value.toLowerCase().includes(search.trim().toLowerCase())
  const start = () => { setPage('workbench'); setActiveSessionId(undefined); setMessages([]); setChatProgress([]); setNotice(''); setSearch('') }
  const composer = <form className="question-form" onSubmit={ask}>
    <textarea rows={home ? 2 : 1} value={question} onChange={event => setQuestion(event.target.value)}
      onKeyDown={event => {
        if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
          event.preventDefault()
          event.currentTarget.form?.requestSubmit()
        }
      }}
      placeholder={home ? '输入问题，从知识库中查找答案…' : '继续追问当前知识库…'} aria-label="问题" disabled={!selectedId || busy} />
    <div className="tools">
      <Icon name="folder" />
      <select aria-label="提问范围" disabled={busy || !selectedId} value={selectedId} onChange={event => { start(); setSelectedId(event.target.value) }}>
        {!selectedId && <option value="">先创建知识库</option>}
        {knowledgeBases.map(kb => <option key={kb.id} value={kb.id}>{kb.name}</option>)}
      </select>
      <small>问答 · 最多 {topK} 个来源</small>
      {chatStreaming ? <button key="chat-cancel" className="cancel" type="button" onClick={cancelChat}>取消</button> :
        <button key="chat-submit" className="send" aria-label="提问" title="提问（Ctrl / ⌘ + Enter）" disabled={!selectedId || busy || !question.trim()}><Icon name="send" /></button>}
    </div>
  </form>
  const modelGuide = page === 'workbench' && modelConfigured === false && <div className="notice">尚未配置生成模型。你可以先管理文档，或<button className="text-button" disabled={chatStreaming} onClick={() => setSettingsOpen(true)}>前往设置自己的 API</button>。</div>
  const sessionList = <ul className="session-list">{sessions.filter(s => home || matches(s.title || '未命名对话')).slice(0, home ? 3 : undefined).map(session =>
    <li key={session.id}><button disabled={busy} className={session.id === activeSessionId ? 'session-active' : ''} onClick={() => openSession(session.id)}>
      <Icon name="chat"/><span>{session.title || '未命名对话'}</span><small>{session.message_count} 条消息</small>
    </button></li>)}</ul>
  return <main className="app-shell">
    <aside className="sidebar">
      <div className="brand"><Icon name="file"/>Evidence Studio</div>
      <nav aria-label="主导航">
        <button disabled={chatStreaming} aria-current={page === 'workbench' ? 'page' : undefined} onClick={() => setPage('workbench')}><Icon name="chat"/>检索与问答</button>
        <button disabled={chatStreaming} aria-current={page === 'history' ? 'page' : undefined} onClick={() => setPage('history')}><Icon name="history"/>历史记录</button>
        <button disabled={chatStreaming} aria-current={page === 'documents' ? 'page' : undefined} onClick={() => setPage('documents')}><Icon name="file"/>文档与索引</button>
      </nav>
      <section aria-label="知识库列表" className="libraries"><h2>知识库</h2>
        {knowledgeBases.map(kb => <button key={kb.id} disabled={busy} aria-pressed={kb.id === selectedId}
          onClick={() => { if (selectedId !== kb.id) { start(); setSelectedId(kb.id) } else setPage('workbench') }}>
          <Icon name="folder"/><span>{kb.name}</span><small>{kb.document_count}</small>
        </button>)}
        <button disabled={busy} aria-label="新建知识库" onClick={() => setCreating(true)}>＋　新建知识库</button>
      </section>
      <button className="settings" disabled={chatStreaming} onClick={() => setSettingsOpen(true)}><Icon name="settings"/>模型设置</button>
    </aside>
    <section className="content">
      <header><span>工作空间　 /　 {activeKnowledgeBase?.name || '可信知识库工作台'}</span>
        {conversation && <button disabled={busy} onClick={start}>＋ 新提问</button>}
      </header>
      {notice && <p className="notice" role="status">{notice}</p>}
      {loading && <p className="notice" role="status">正在加载知识库…</p>}
      {loadError && <p className="notice" role="alert">{loadError}。
        <button className="text-button" disabled={busy} onClick={() => selectedId ? refreshContent(selectedId) : loadLibraries()}>重新加载</button>
      </p>}
      {chatProgress.length > 0 && <ol className="chat-progress" aria-label="问答进度" aria-live="polite">
        {chatProgress.map((item, index) => <li key={`${item.stage}-${index}`}><span>{item.message}</span>{item.count_scope && <small>{item.count_scope}</small>}</li>)}
      </ol>}
      {home && <div className="hub"><h1 aria-label="可信知识库工作台">检索与问答</h1>{composer}
        <small>生成回答时，问题、选中片段及其文件名和章节会发送给模型服务。追问还会附带最近两次提问。</small>{modelGuide}</div>}
      <div className="scroll" key={page + selectedId}>
        <div className="page">
          {home && sessions.length > 0 && <section><div className="heading"><h2>最近提问</h2><button disabled={chatStreaming} onClick={() => setPage('history')}>全部记录 ›</button></div>{sessionList}</section>}
          {page === 'history' && <section>
            <h1>历史记录</h1><p>成功问答和引用快照保存在本机 SQLite。</p>
            <input type="search" aria-label="搜索历史标题" placeholder="搜索历史标题" value={search} onChange={e => setSearch(e.target.value)}/>
            {selectedId && sessionList}
            {!loading && !loadError && (!selectedId ? <p>请选择知识库查看历史。</p> :
              !sessions.some(s => matches(s.title || '未命名对话')) && <p>{sessions.length ? '暂无匹配的对话。' : '还没有历史记录。'}</p>)}
          </section>}
          {conversation && messageView}
          {(home || page === 'documents') && <section className="documents">
            {page === 'documents' && <input type="search" aria-label="搜索文档名" placeholder="搜索文档名" value={search} onChange={e => setSearch(e.target.value)}/>}
            <div className="panel-heading">
              <div><h2>文档与索引</h2>{!home && <p>支持 Markdown、TXT、DOCX、可复制文本 PDF。</p>}</div>
              {indexStatus && <small>{statusText[indexStatus.status] || indexStatus.status}</small>}
              {home && <button disabled={chatStreaming} onClick={() => setPage('documents')}>管理文档 ›</button>}
            </div>
            <div className="inline-actions">
              <label className="upload-button">上传资料（可多选）
                <input type="file" accept=".md,.markdown,.txt,.docx,.pdf" multiple onChange={upload} disabled={!selectedId || busy}/>
              </label>
              {indexableDocuments.length > 0 && <button onClick={() => indexDocuments(indexableDocuments)} disabled={busy}>
                全部开始索引（{indexableDocuments.length}）
              </button>}
            </div>
            {indexProgress && <section className="index-progress" aria-live="polite"><strong>{indexProgressText}</strong>{indexProgress.currentFilename && <small>当前：{indexProgress.currentFilename}</small>}<progress aria-label="索引进度" value={indexProgress.completed} max={indexProgress.total}/>{indexProgress.failures > 0 && <small className="error-text">失败：{indexProgress.failures} 份</small>}</section>}
            {!selectedId ? !loading && !loadError && <p className="empty-state">先创建或选择一个知识库。</p> :
              <ul className="document-list">{documents.filter(d => home || matches(d.original_filename)).slice(0, home ? 5 : undefined).map(doc =>
                <li key={doc.id}>
                  <Icon name="file"/>
                  <div>
                    <strong>{doc.original_filename}</strong>
                    <small>{Math.ceil(doc.size_bytes / 1024)} KB · {statusText[doc.status] || doc.status}</small>
                    {doc.task.error_message && <small className="error-text">{doc.task.error_message}</small>}
                  </div>
                  <div className="inline-actions">
                    {canIndex(doc) && <button onClick={() => indexDocuments([doc])} disabled={busy}>{doc.status === 'failed' ? '重试索引' : '开始索引'}</button>}
                    {!home && <button className="text-button danger" onClick={() => removeDocument(doc.id)} disabled={busy}>删除</button>}
                  </div>
                </li>)}
              </ul>}
            {selectedId && !loading && !loadError && !documents.length && <p className="empty-state">还没有资料。上传后再手动索引。</p>}
            {!home && documents.length > 0 && !documents.some(d => matches(d.original_filename)) && <p>没有匹配的文档。</p>}
          </section>}

        </div>
      </div>
      {conversation && <div className="dock">{composer}{modelGuide}</div>}
    </section>
    {settingsOpen && <Sheet title="模型设置" close={() => setSettingsOpen(false)}>
      <section className="settings-panel">
        <ModelSettings onConfigured={() => setModelConfigured(true)} />
        <label>每次问答使用的来源数
          <select value={topK} onChange={event => updateTopK(Number(event.target.value))}>
            {[1, 2, 3, 4, 5].map(value => <option key={value} value={value}>{value} 条</option>)}
          </select>
        </label>
        {temporaryLimit && <p role="status">浏览器无法保存来源数，本次更改仅在当前页面生效。</p>}
        <dl>
          <div><dt>Embedding</dt><dd>{indexStatus?.embedding_model || '选择知识库后显示'}</dd></div>
          <div><dt>回答策略</dt><dd>严格依据来源；无可靠证据拒答</dd></div>
        </dl>
      </section>
    </Sheet>}
    {creating && <Sheet title="新建知识库" close={() => setCreating(false)}>
      <form onSubmit={createKnowledgeBase}><label>知识库名称<input required value={name} onChange={e => setName(e.target.value)} placeholder="例如：LangGraph 学习笔记"/></label>
        <p>文档与索引保存在本机。</p><button className="primary" disabled={busy || !name.trim()}>创建知识库</button>
        {notice && <p role="status">{notice}</p>}
      </form>
    </Sheet>}
  </main>
}

export default App
