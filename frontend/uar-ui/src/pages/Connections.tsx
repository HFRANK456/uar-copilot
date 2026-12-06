import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useApi, useConnections, type Connection, type ConnectionKind } from '../api'

const GOOGLE_SCOPES =
  'https://www.googleapis.com/auth/admin.directory.user.readonly,https://www.googleapis.com/auth/admin.directory.rolemanagement.readonly'

function errorText(err: unknown) {
  return err instanceof Error ? err.message : 'Something went wrong'
}

const ENTRA_PERMISSIONS = ['User.Read.All', 'RoleManagement.Read.Directory', 'AuditLog.Read.All']

function providerName(id?: string) {
  return (id ?? 'HR system').replace(/_/g, ' ').replace(/\b\w/g, (ch) => ch.toUpperCase())
}

function describe(c: Connection) {
  if (c.kind === 'finch') return `${providerName(c.config.provider_id)} through Finch${c.config.company_name ? ` · ${c.config.company_name}` : ''} · HR roster`
  if (c.kind === 'entra_id') return `tenant ${c.config.tenant_id} · app ${c.config.client_id}`
  if (c.kind === 'google_workspace') return `${c.config.domain} · acting as ${c.config.admin_email}`
  const tickets = c.config.project_key ? `tickets go to project ${c.config.project_key}` : 'no ticket project set'
  return `${c.config.site?.replace('https://', '')} · ${c.config.email} · ${tickets}`
}

function StatusTag({ c }: { c: Connection }) {
  if (c.status === 'ok') return <span className="status-pill status-matched">Working</span>
  if (c.status === 'error') return <span className="status-pill status-unmatched">Not working</span>
  return <span className="status-pill status-not_resolved">Not tested</span>
}

/** Workspace settings: add, test and remove connections to Google Workspace and Jira Cloud. */
export function ConnectionsPanel() {
  const api = useApi()
  const { connections, error: loadError, reload } = useConnections(true)
  const [kind, setKind] = useState<ConnectionKind | ''>('')
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [formKey, setFormKey] = useState(0)

  // Google Workspace
  const [adminEmail, setAdminEmail] = useState('')
  const [keyFile, setKeyFile] = useState<{ name: string; json: Record<string, unknown> } | null>(null)
  // Jira Cloud
  const [site, setSite] = useState('')
  const [jiraEmail, setJiraEmail] = useState('')
  const [token, setToken] = useState('')
  const [projectKey, setProjectKey] = useState('')
  // Microsoft Entra ID
  const [tenantId, setTenantId] = useState('')
  const [clientId, setClientId] = useState('')
  const [clientSecret, setClientSecret] = useState('')
  // HR system through Finch
  const [companyName, setCompanyName] = useState('')

  async function run(label: string, fn: () => Promise<string | void>) {
    setBusy(label)
    setError(null)
    setNotice(null)
    try {
      const ok = await fn()
      if (ok) setNotice(ok)
    } catch (err) {
      setError(errorText(err))
    } finally {
      await reload()
      setBusy(null)
    }
  }

  async function readKey(file: File | undefined) {
    setKeyFile(null)
    if (!file) return
    try {
      const json = JSON.parse(await file.text()) as Record<string, unknown>
      if (json.type !== 'service_account' || !json.private_key) {
        setError("That file isn't a service account key. In Google Cloud, open the service account → Keys → Add key → JSON.")
        return
      }
      setError(null)
      setKeyFile({ name: file.name, json })
    } catch {
      setError("That file isn't valid JSON. Download the key again as JSON.")
    }
  }

  function resetForm() {
    setKind('')
    setAdminEmail('')
    setKeyFile(null)
    setSite('')
    setJiraEmail('')
    setToken('')
    setProjectKey('')
    setTenantId('')
    setClientId('')
    setClientSecret('')
    setCompanyName('')
    setFormKey((k) => k + 1)
  }

  async function startFinch() {
    await run('add', async () => {
      const r = await api<{ connect_url: string }>('/connections/finch/session', {
        method: 'POST', body: JSON.stringify({ company_name: companyName }),
      })
      window.location.assign(r.connect_url)
    })
  }

  async function add() {
    if (kind === 'finch') return startFinch()
    const body =
      kind === 'google_workspace'
        ? { kind, config: { admin_email: adminEmail }, secret: { service_account: keyFile?.json } }
        : kind === 'entra_id'
          ? { kind, config: { tenant_id: tenantId, client_id: clientId }, secret: { client_secret: clientSecret } }
          : { kind, config: { site, email: jiraEmail, project_key: projectKey }, secret: { api_token: token } }
    await run('add', async () => {
      const created = await api<Connection>('/connections', { method: 'POST', body: JSON.stringify(body) })
      resetForm()
      try {
        const tested = await api<Connection>(`/connections/${created.id}/test`, { method: 'POST' })
        return `${created.label} connected. ${tested.message ?? ''}`
      } catch (err) {
        throw new Error(`${created.label} was saved, but the test failed: ${errorText(err)}`)
      }
    })
  }

  const ready =
    kind === 'google_workspace'
      ? adminEmail.includes('@') && keyFile !== null
      : kind === 'jira_cloud'
        ? site.trim() !== '' && jiraEmail.includes('@') && token.trim() !== ''
        : kind === 'entra_id'
          ? tenantId.trim() !== '' && clientId.trim() !== '' && clientSecret.trim() !== ''
          : kind === 'finch'
            ? companyName.trim() !== ''
            : false

  return (
    <section className="panel">
      <div className="panel-header">
        <h2>Connections</h2>
        {connections && <span className="badge">{connections.length}</span>}
      </div>
      <p className="panel-text">
        Pull users and their access straight from your systems, and the HR roster from your payroll or HR
        system, instead of exporting files, and send remediation tickets to Jira. Access is read-only, except creating tickets in the Jira project you choose. Keys are
        stored encrypted and never shown again.
      </p>
      {(error || loadError) && <div className="error">{error || loadError}</div>}
      {notice && <div className="notice">{notice}</div>}

      {connections && connections.length > 0 && (
        <ul className="list">
          {connections.map((c) => (
            <li key={c.id} className="member-row">
              <div className="review-what">
                <strong>{c.label}</strong>
                <span className="identity-sub">{describe(c)}</span>
                {c.status === 'error' && c.last_error && <span className="identity-sub danger-text">{c.last_error}</span>}
                {c.last_checked_at && (
                  <span className="identity-sub">Last checked {new Date(c.last_checked_at).toLocaleString()}</span>
                )}
              </div>
              <div className="member-actions">
                <StatusTag c={c} />
                <button type="button" className="ghost small" disabled={busy !== null}
                  onClick={() => run(`test-${c.id}`, async () => {
                    const r = await api<Connection>(`/connections/${c.id}/test`, { method: 'POST' })
                    return r.message
                  })}>
                  {busy === `test-${c.id}` ? 'Testing…' : 'Test'}
                </button>
                <button type="button" className="ghost small" disabled={busy !== null}
                  onClick={() => {
                    if (!window.confirm(`Remove the ${c.label} connection? Data already pulled into campaigns stays.`)) return
                    void run(`del-${c.id}`, async () => {
                      await api(`/connections/${c.id}`, { method: 'DELETE' })
                      return `${c.label} connection removed.`
                    })
                  }}>
                  Remove
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}

      <div className="connection-form" key={formKey}>
        <label className="field">
          <span>Add a connection</span>
          <select className="text-input" value={kind} onChange={(e) => setKind(e.target.value as ConnectionKind | '')}>
            <option value="">Choose a system…</option>
            <option value="google_workspace">Google Workspace (users, suspended accounts, admin roles)</option>
            <option value="entra_id">Microsoft Entra ID / Microsoft 365 (users, disabled and guest accounts, admin roles)</option>
            <option value="jira_cloud">Jira Cloud (users and groups; remediation tickets)</option>
            <option value="finch">HR roster from payroll: Gusto, ADP, Paychex, Justworks, Rippling and more (through Finch)</option>
          </select>
        </label>

        {kind === 'google_workspace' && (
          <>
            <details className="setup-steps">
              <summary>How to set this up (about 10 minutes, needs a Google super admin)</summary>
              <ol>
                <li>In <strong>console.cloud.google.com</strong>, pick or create a project, then enable the
                  <strong> Admin SDK API</strong> (APIs &amp; Services → Library).</li>
                <li>IAM &amp; Admin → Service accounts → <strong>Create service account</strong> (no roles needed).
                  Open it → Keys → Add key → <strong>JSON</strong>. A file downloads.</li>
                <li>Copy the service account's <strong>Client ID</strong> (a long number, on its Details tab).</li>
                <li>In <strong>admin.google.com</strong>: Security → Access and data control → API controls →
                  <strong> Manage domain-wide delegation</strong> → Add new. Paste the Client ID and these scopes:
                  <code className="scopes">{GOOGLE_SCOPES}</code></li>
                <li>Below, enter the email of a Google admin to act as, and choose the JSON file.</li>
              </ol>
              <p className="hint">Both scopes are read-only: the connector can't change anything in Google.</p>
            </details>
            <label className="field">
              <span>Google admin email</span>
              <input type="email" value={adminEmail} onChange={(e) => setAdminEmail(e.target.value)}
                placeholder="it-admin@company.com" autoComplete="off" />
            </label>
            <label className="field">
              <span>Service account key (JSON file)</span>
              <input type="file" accept=".json,application/json" onChange={(e) => void readKey(e.target.files?.[0])} />
            </label>
            {keyFile && <p className="hint">Key for {String(keyFile.json.client_email)} ready.</p>}
          </>
        )}

        {kind === 'entra_id' && (
          <>
            <details className="setup-steps">
              <summary>How to set this up (about 5 minutes, needs a Microsoft 365 / Entra admin)</summary>
              <ol>
                <li>Go to <strong>entra.microsoft.com</strong> → Applications → <strong>App registrations</strong> →
                  {' '}<strong>New registration</strong>. Name it "UAR Copilot", keep "Single tenant", click Register.</li>
                <li>On the app's <strong>Overview</strong>, copy the <strong>Application (client) ID</strong> and the
                  {' '}<strong>Directory (tenant) ID</strong>.</li>
                <li><strong>API permissions</strong> → Add a permission → Microsoft Graph → <strong>Application
                  permissions</strong>, tick:
                  <code className="scopes">{ENTRA_PERMISSIONS.join(', ')}</code>
                  then click <strong>Grant admin consent</strong>.</li>
                <li><strong>Certificates &amp; secrets</strong> → New client secret → copy its <strong>Value</strong>
                  {' '}(shown only once). Note when it expires.</li>
              </ol>
              <p className="hint">
                All three permissions are read-only. Last sign-in dates need Entra ID P1 or P2 (included in Microsoft
                365 Business Premium and E3/E5); without it the connection still works, just without them.
              </p>
            </details>
            <label className="field">
              <span>Directory (tenant) ID</span>
              <input value={tenantId} onChange={(e) => setTenantId(e.target.value)}
                placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" autoComplete="off" />
            </label>
            <label className="field">
              <span>Application (client) ID</span>
              <input value={clientId} onChange={(e) => setClientId(e.target.value)}
                placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" autoComplete="off" />
            </label>
            <label className="field">
              <span>Client secret value</span>
              <input type="password" value={clientSecret} onChange={(e) => setClientSecret(e.target.value)}
                autoComplete="new-password" />
            </label>
          </>
        )}

        {kind === 'jira_cloud' && (
          <>
            <details className="setup-steps">
              <summary>How to set this up (2 minutes, needs a Jira admin account)</summary>
              <ol>
                <li>Signed in as a Jira admin, go to <strong>id.atlassian.com/manage-profile/security/api-tokens</strong>
                  {' '}→ <strong>Create API token</strong>. Name it "UAR Copilot", copy the token.</li>
                <li>Enter your Jira site, that admin's email and the token below.</li>
                <li>Optional: a project key (like IT) to send remediation tickets to.</li>
              </ol>
              <p className="hint">
                The token acts as that person. UAR Copilot only reads users and groups, and creates tickets when you
                click Send to Jira.
              </p>
            </details>
            <label className="field">
              <span>Jira site</span>
              <input value={site} onChange={(e) => setSite(e.target.value)} placeholder="yourcompany.atlassian.net" />
            </label>
            <label className="field">
              <span>Atlassian account email</span>
              <input type="email" value={jiraEmail} onChange={(e) => setJiraEmail(e.target.value)}
                placeholder="it-admin@company.com" autoComplete="off" />
            </label>
            <label className="field">
              <span>API token</span>
              <input type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="new-password" />
            </label>
            <label className="field">
              <span>Project key for tickets (optional)</span>
              <input value={projectKey} onChange={(e) => setProjectKey(e.target.value.toUpperCase())} placeholder="IT"
                maxLength={20} />
            </label>
          </>
        )}

        {kind === 'finch' && (
          <>
            <details className="setup-steps" open>
              <summary>How this works (about 3 minutes, needs someone who can sign in to payroll)</summary>
              <ol>
                <li>Enter the company's name and click <strong>Continue to Finch</strong>.</li>
                <li>Finch opens. Pick the payroll or HR system (Gusto, ADP, Paychex, Justworks, Rippling, …) and sign
                  in as an admin of it, or follow Finch's steps to invite UAR Copilot as a user.</li>
                <li>Approve the requested data. Finch sends you back here and the connection is tested.</li>
              </ol>
              <p className="hint">
                Read-only. UAR Copilot reads the employee directory, work emails, managers, departments, titles,
                employment status and start and end dates. It doesn't ask for pay, tax or Social Security numbers.
                The first sync can take a few minutes for some providers.
              </p>
            </details>
            <label className="field">
              <span>Company name</span>
              <input value={companyName} onChange={(e) => setCompanyName(e.target.value)} placeholder="Acme Inc."
                maxLength={255} autoComplete="off" />
            </label>
          </>
        )}

        {kind && (
          <button type="button" className="primary" disabled={!ready || busy !== null} onClick={add}>
            {busy === 'add' ? 'Connecting…' : kind === 'finch' ? 'Continue to Finch' : 'Connect and test'}
          </button>
        )}
      </div>
    </section>
  )
}

/** Finch sends the browser here after the payroll sign-in, with a one-time code to finish the connection. */
export function FinchCallbackPage() {
  const api = useApi()
  const [params] = useSearchParams()
  const code = params.get('code')
  const finchError = params.get('error_description') || params.get('error')
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(
    code ? null : { ok: false, text: finchError ? `Finch: ${finchError}` : 'Finch did not send a sign-in code back.' },
  )
  const started = useRef(false)

  useEffect(() => {
    if (!code || started.current) return
    started.current = true
    api<Connection>('/connections/finch/complete', { method: 'POST', body: JSON.stringify({ code }) })
      .then((c) =>
        setResult({
          ok: c.status === 'ok',
          text: c.status === 'ok' ? `${c.name} connected. ${c.message ?? ''}` : `${c.name} was saved, but: ${c.message ?? c.last_error}`,
        }),
      )
      .catch((err) => setResult({ ok: false, text: errorText(err) }))
  }, [api, code])

  return (
    <section className="panel">
      <div className="panel-header">
        <h2>Connecting your HR system</h2>
      </div>
      {!result && <p className="panel-text">Finishing the connection with Finch…</p>}
      {result && <div className={result.ok ? 'notice' : 'error'}>{result.text}</div>}
      {result && (
        <p className="panel-text">
          <Link to="/workspace">Back to Workspace settings</Link>
          {result.ok && ' · In a campaign, use Sources → Pull from a connection to load the HR roster.'}
        </p>
      )}
    </section>
  )
}
