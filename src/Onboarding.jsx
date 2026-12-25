import React, { useEffect, useRef, useState } from 'react'

const STEPS = ['欢迎', '运行环境', '模型服务', '初始化后端']

function StatusBadge({ ok, text }) {
  return <span className={`ob-badge ${ok ? 'ok' : 'miss'}`}>{ok ? '✓ ' + (text || '已就绪') : '✗ ' + (text || '未检测到')}</span>
}

export default function Onboarding({ onDone }) {
  const api = window.saDesktop || {}
  const [step, setStep] = useState(0)
  const [env, setEnv] = useState(null)
  const [detecting, setDetecting] = useState(false)
  const [installing, setInstalling] = useState('')
  const [logs, setLogs] = useState('')
  const [mode, setMode] = useState('existing')
  const [form, setForm] = useState({
    providerId: 'custom', baseUrl: '', wireApi: 'responses',
    envKey: 'CUSTOM_API_KEY', apiKey: '', routerModel: '', workerModel: '',
  })
  const [saving, setSaving] = useState(false)
  const [providerSaved, setProviderSaved] = useState(false)
  const [configError, setConfigError] = useState('')
  const [initState, setInitState] = useState('idle')
  const logRef = useRef(null)

  const setField = (k, v) => setForm((prev) => ({ ...prev, [k]: v }))

  useEffect(() => {
    let alive = true
    const off = api.onSetupLog && api.onSetupLog((line) => {
      if (alive) setLogs((prev) => (prev ? prev + '\n' + line : line))
    })
    return () => { alive = false; off && off() }
  }, [])

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [logs])

  const detect = async () => {
    setDetecting(true)
    try {
      const d = await api.setupDetect()
      if (d && d.ok) {
        setEnv(d)
        const cfg = d.codexConfig || {}
        setMode(cfg.configured ? 'existing' : 'custom')
        setForm((prev) => ({
          ...prev,
          providerId: cfg.provider || 'custom',
          baseUrl: cfg.baseUrl || '',
          wireApi: cfg.wireApi || 'responses',
          envKey: cfg.envKey || ((prev.providerId || 'custom').toUpperCase().replace(/[^A-Z0-9]/g, '_') + '_API_KEY'),
          routerModel: cfg.model || (cfg.models && cfg.models[0]) || '',
          workerModel: (cfg.models && cfg.models.find((m) => m !== cfg.model)) || cfg.model || '',
        }))
      }
    } finally {
      setDetecting(false)
    }
  }

  useEffect(() => {
    if (step === 1 && !env && !detecting) detect()
  }, [step])

  const install = async (target) => {
    if (installing) return
    setInstalling(target)
    setLogs('')
    try {
      const r = await api.setupInstall(target)
      if (r && r.ok) {
        await detect()
      } else {
        setLogs((prev) => (prev ? prev + '\n' : '') + '安装失败：' + ((r && r.error) || '未知错误，可手动安装后点击重新检测'))
      }
    } finally {
      setInstalling('')
    }
  }

  const saveProvider = async () => {
    setSaving(true)
    setConfigError('')
    try {
      const r = await api.setupSaveProvider(form)
      if (r && r.ok) {
        setProviderSaved(true)
        setEnv((prev) => ({ ...(prev || {}), codexConfig: r.config }))
        return true
      }
      setConfigError((r && r.error) || '保存失败')
      return false
    } finally {
      setSaving(false)
    }
  }

  const useExisting = async () => {
    setSaving(true)
    setConfigError('')
    try {
      const r = await api.setupUseExisting()
      if (r && r.ok) {
        setProviderSaved(true)
        setEnv((prev) => ({ ...(prev || {}), codexConfig: r.config }))
        return true
      }
      setConfigError((r && r.error) || '无法读取已有配置')
      return false
    } finally {
      setSaving(false)
    }
  }

  const goNextFromEnv = () => {
    if (env && env.python?.found && env.codex?.found) setStep(2)
  }

  const goNextFromModel = async () => {
    if (mode === 'existing') {
      const ok = providerSaved || (env && env.codexConfig?.configured && await useExisting())
      if (ok) setStep(3)
      else setConfigError('当前未检测到完整的 Codex 配置，请改为「自定义模型服务」填写后保存。')
    } else {
      const ok = providerSaved || await saveProvider()
      if (ok) setStep(3)
    }
  }

  const finish = async () => {
    if (initState === 'running') return
    setInitState('running')
    setLogs('')
    try {
      const r = await api.setupComplete({
        mode,
        pythonPath: env?.python?.path || '',
        codexPath: env?.codex?.path || '',
      })
      if (r && r.ok) {
        setInitState('ok')
      } else {
        setInitState('error')
        const tail = (r && (r.error || r.logs)) || '后端启动失败'
        setLogs((prev) => (prev ? prev + '\n' : '') + tail)
      }
    } catch (e) {
      setInitState('error')
      setLogs((prev) => (prev ? prev + '\n' : '') + String(e.message || e))
    }
  }

  const cfg = env?.codexConfig || {}

  return (
    <div className="ob-root">
      <div className="ob-card">
        <div className="ob-top">
          <div className="ob-brand">
            <img src="./icon.png" alt="" className="ob-logo" />
            <div>
              <div className="ob-title">欢迎使用 SuperCodex</div>
              <div className="ob-sub">首次启动初始化 · 只需几步完成环境与后端设置</div>
            </div>
          </div>
          <div className="ob-steps">
            {STEPS.map((s, i) => (
              <div key={s} className={`ob-step ${i === step ? 'active' : i < step ? 'done' : ''}`}>
                <span className="ob-step-dot">{i < step ? '✓' : i + 1}</span>
                <span>{s}</span>
              </div>
            ))}
          </div>
        </div>

        <div className="ob-body">
          {step === 0 && (
            <div className="ob-welcome">
              <div className="ob-welcome-badge">The harness of the harness</div>
              <h2>给 Codex 补上 SuperAgent 编排能力的本地 AI 编程工作台</h2>
              <p>接下来向导会带你完成三件事：</p>
              <ul>
                <li><b>检测运行环境</b>：确认本机具备 Python 3.10+ 与 Codex CLI，缺失时可一键自动安装。</li>
                <li><b>配置模型服务</b>：沿用你本机已配好的 Codex，或填写自己的模型服务地址、密钥与模型名。</li>
                <li><b>初始化后端</b>：创建 <code>~/.superagent</code> 配置与目录、启动项目后端并完成健康检查。</li>
              </ul>
              <p className="ob-muted">所有配置只保存在本机，不会上传到任何第三方。</p>
            </div>
          )}

          {step === 1 && (
            <div className="ob-env">
              <div className="ob-row-head">
                <h3>运行环境检测</h3>
                <button className="ob-btn ghost" disabled={detecting || !!installing} onClick={detect}>{detecting ? '检测中…' : '重新检测'}</button>
              </div>
              <div className="ob-env-list">
                <div className="ob-env-item">
                  <div className="ob-env-info">
                    <div className="ob-env-name">Python <span className="ob-req">必需</span></div>
                    <div className="ob-env-detail">{env?.python?.found ? `${env.python.path} · ${env.python.version}` : '需要 Python 3.10 及以上版本'}</div>
                  </div>
                  <div className="ob-env-act">
                    <StatusBadge ok={env?.python?.found} />
                    {env && !env.python?.found && (
                      <button className="ob-btn" disabled={!!installing} onClick={() => install('python')}>{installing === 'python' ? '安装中…' : '一键安装'}</button>
                    )}
                  </div>
                </div>
                <div className="ob-env-item">
                  <div className="ob-env-info">
                    <div className="ob-env-name">Codex CLI <span className="ob-req">必需</span></div>
                    <div className="ob-env-detail">{env?.codex?.found ? `${env.codex.path} · ${env.codex.version}` : '通过 npm 安装 @openai/codex（需要 Node.js / npm）'}</div>
                  </div>
                  <div className="ob-env-act">
                    <StatusBadge ok={env?.codex?.found} />
                    {env && !env.codex?.found && (
                      <button className="ob-btn" disabled={!!installing} onClick={() => install('codex')}>{installing === 'codex' ? '安装中…' : 'npm 安装'}</button>
                    )}
                  </div>
                </div>
                <div className="ob-env-item">
                  <div className="ob-env-info">
                    <div className="ob-env-name">Node.js / npm <span className="ob-opt">用于安装 Codex</span></div>
                    <div className="ob-env-detail">Node {env?.node?.found ? env.node.version : '未检测到'} · npm {env?.npm?.found ? env.npm.version : '未检测到'}</div>
                  </div>
                  <div className="ob-env-act">
                    <StatusBadge ok={env?.node?.found} text={env?.node?.found ? '已就绪' : '未检测到'} />
                    {env && !env.node?.found && (
                      <button className="ob-btn" disabled={!!installing} onClick={() => install('node')}>{installing === 'node' ? '安装中…' : '一键安装'}</button>
                    )}
                  </div>
                </div>
              </div>
              {logs && <pre className="ob-log" ref={logRef}>{logs}</pre>}
              <p className="ob-muted">若自动安装失败（例如没有 winget），可以手动安装对应工具后点击「重新检测」。</p>
            </div>
          )}

          {step === 2 && (
            <div className="ob-model">
              <h3>模型服务配置</h3>
              {cfg.configured && (
                <div className="ob-existing">
                  <div className="ob-existing-title">✓ 检测到本机已有可用的 Codex 配置</div>
                  <div className="ob-existing-detail">
                    服务商 <b>{cfg.provider}</b>{cfg.baseUrl ? <> · 地址 <b>{cfg.baseUrl}</b></> : null} · 模型 <b>{cfg.model}</b>
                    {cfg.models?.length ? <> · 可用模型 {cfg.models.join('、')}</> : null}
                  </div>
                </div>
              )}
              <div className="ob-mode-tabs">
                <button className={`ob-mode-tab ${mode === 'existing' ? 'active' : ''}`} disabled={!cfg.configured} onClick={() => { setMode('existing'); setProviderSaved(false); setConfigError('') }}>沿用已有 Codex 配置</button>
                <button className={`ob-mode-tab ${mode === 'custom' ? 'active' : ''}`} onClick={() => { setMode('custom'); setProviderSaved(false); setConfigError('') }}>自定义模型服务</button>
              </div>

              {mode === 'existing' ? (
                <div className="ob-existing-box">
                  <p>直接复用 <code>{cfg.provider || 'Codex'}</code> 的配置（<code>{env?.home}\.codex\config.toml</code> 与 <code>.env</code> 中的密钥），并把模型名同步到 SuperAgent 配置。</p>
                  {providerSaved ? <div className="ob-ok-line">✓ 已读取并同步模型配置</div> : (
                    <button className="ob-btn" disabled={saving || !cfg.configured} onClick={useExisting}>{saving ? '读取中…' : '读取并同步已有配置'}</button>
                  )}
                </div>
              ) : (
                <div className="ob-form">
                  <div className="ob-field">
                    <label>服务商标识（provider id）</label>
                    <input value={form.providerId} onChange={(e) => { const v = e.target.value; setField('providerId', v); setField('envKey', v.toUpperCase().replace(/[^A-Z0-9]/g, '_') + '_API_KEY') }} placeholder="custom" />
                  </div>
                  <div className="ob-field">
                    <label>Base URL</label>
                    <input value={form.baseUrl} onChange={(e) => setField('baseUrl', e.target.value)} placeholder="https://api.openai.com/v1 或你的中转地址" />
                  </div>
                  <div className="ob-field-row">
                    <div className="ob-field">
                      <label>接口协议（wire_api）</label>
                      <select value={form.wireApi} onChange={(e) => setField('wireApi', e.target.value)}>
                        <option value="responses">responses</option>
                        <option value="chat">chat</option>
                      </select>
                    </div>
                    <div className="ob-field">
                      <label>密钥环境变量名</label>
                      <input value={form.envKey} onChange={(e) => setField('envKey', e.target.value)} placeholder="CUSTOM_API_KEY" />
                    </div>
                  </div>
                  <div className="ob-field">
                    <label>API Key <span className="ob-muted">（写入 ~/.codex/.env，仅保存在本机）</span></label>
                    <input type="password" value={form.apiKey} onChange={(e) => setField('apiKey', e.target.value)} placeholder="sk-…" autoComplete="off" />
                  </div>
                  <div className="ob-field-row">
                    <div className="ob-field">
                      <label>主会话模型（router）</label>
                      <input value={form.routerModel} onChange={(e) => setField('routerModel', e.target.value)} placeholder="例如 gpt-6.3-astra" />
                    </div>
                    <div className="ob-field">
                      <label>工人模型（worker）</label>
                      <input value={form.workerModel} onChange={(e) => setField('workerModel', e.target.value)} placeholder="留空则与主会话相同" />
                    </div>
                  </div>
                  <div className="ob-form-actions">
                    <button className="ob-btn" disabled={saving} onClick={saveProvider}>{saving ? '保存中…' : providerSaved ? '重新保存配置' : '保存模型服务配置'}</button>
                    {providerSaved && <span className="ob-ok-line">✓ 已写入 Codex 配置与 SuperAgent 配置</span>}
                  </div>
                </div>
              )}
              {configError && <div className="ob-error">{configError}</div>}
            </div>
          )}

          {step === 3 && (
            <div className="ob-init">
              <h3>初始化后端</h3>
              <ul className="ob-init-list">
                <li>把内置 schema 与默认配置初始化到 <code>{env?.agentDir || '~/.superagent'}</code>（只补缺、不覆盖已有配置）</li>
                <li>把所选模型写入 SuperAgent 配置</li>
                <li>为当前工作区启动 Python 后端并完成 <code>/api/health</code> 健康检查</li>
              </ul>
              <div className="ob-init-actions">
                <button className="ob-btn primary" disabled={initState === 'running' || initState === 'ok'} onClick={finish}>
                  {initState === 'running' ? '正在初始化并启动后端…' : initState === 'ok' ? '✓ 后端已就绪' : initState === 'error' ? '重试初始化' : '初始化并启动后端'}
                </button>
                {initState === 'running' && <span className="ob-spinner" />}
              </div>
              {logs && <pre className="ob-log" ref={logRef}>{logs}</pre>}
              {initState === 'error' && <div className="ob-error">后端未能就绪，请查看上方日志；确认 Python 与 Codex 可用后点击「重试初始化」。</div>}
            </div>
          )}
        </div>

        <div className="ob-foot">
          <button className="ob-btn ghost" disabled={step === 0 || initState === 'running'} onClick={() => { setStep((s) => Math.max(0, s - 1)); setConfigError('') }}>上一步</button>
          <div className="ob-foot-right">
            {step === 0 && <button className="ob-btn primary" onClick={() => setStep(1)}>开始初始化</button>}
            {step === 1 && <button className="ob-btn primary" disabled={!env || !env.python?.found || !env.codex?.found} onClick={goNextFromEnv}>下一步</button>}
            {step === 2 && <button className="ob-btn primary" disabled={saving} onClick={goNextFromModel}>下一步</button>}
            {step === 3 && initState === 'ok' && <button className="ob-btn primary" onClick={() => onDone && onDone()}>进入 SuperCodex</button>}
          </div>
        </div>
      </div>
    </div>
  )
}
