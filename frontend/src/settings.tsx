import {useState, type FormEvent, type ReactNode} from 'react';
import {api, errorText, type AnswerMode, type AnswerSummary, type BoardSettings, type OperatorSettings, type SettingsValues} from './model';

function operatorFields({provider, model, request_updates, promote_waiting, approve_inbox, reply_messages, review_status, idle_check_minutes, instructions}: OperatorSettings): OperatorSettings {
  return {provider, model, request_updates, promote_waiting, approve_inbox, reply_messages, review_status, idle_check_minutes, instructions};
}

function values(settings: BoardSettings): SettingsValues {
  const {preferred_phase_minutes, auto_approve_inbox, preserve_interactivity, presets} = settings;
  return {...operatorFields(settings), preferred_phase_minutes, auto_approve_inbox, preserve_interactivity, presets};
}

const operatorOptions = [
  ['request_updates', 'Ask holders for updates', 'Ask running holders to report progress when others are waiting for the same resources.'],
  ['promote_waiting', 'Promote waiting reservations', 'Raise the priority of a waiting reservation after a short delay.'],
  ['approve_inbox', 'Review inbox read requests', 'Let the model decide which routine reads to approve.'],
  ['reply_messages', 'Reply to session messages', 'Review direct and broadcast messages and reply when useful.'],
  ['review_status', 'Review status changes', 'Flag significant changes in Operator decisions.'],
] as const;

export function Settings({current, onSaved, children}: {current: BoardSettings; onSaved: (next: BoardSettings) => void; children?: ReactNode}) {
  const [draft, setDraft] = useState<{base: BoardSettings; fields: SettingsValues}>();
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{message: string; error?: boolean}>();
  const [presetName, setPresetName] = useState('');
  const [selectedName, setSelectedName] = useState('');
  const fields = draft?.fields ?? values(current);
  const dirty = draft && JSON.stringify(fields) !== JSON.stringify(values(current));
  const stale = draft && JSON.stringify(draft.base) !== JSON.stringify(current);

  const selected = fields.presets?.find(p => p.name === selectedName);
  function savePreset() {
    const name = presetName.trim();
    if (!name || !fields.provider) return;
    if (fields.presets.some(p => p.name.toLowerCase() === name.toLowerCase())) {
      setFeedback({message: 'This name is already in use. Choose another name or update the existing preset.', error: true});
      return;
    }
    edit({presets: [...fields.presets, {name, settings: operatorFields(fields)}]});
    setSelectedName(name);
    setPresetName('');
  }

  function edit(patch: Partial<SettingsValues>) {
    setDraft({base: draft?.base ?? current, fields: {...fields, ...patch}});
    setFeedback(undefined);
  }

  async function save(settings: SettingsValues | null) {
    setBusy(true);
    setFeedback(undefined);
    try {
      const result = await api<BoardSettings>('/api/action', {
        action: 'save_settings', data: {expected: draft?.base ?? current, settings},
      });
      onSaved(result);
      setDraft(undefined);
      setFeedback({message: settings ? 'Settings saved.' : 'Configuration file settings restored.'});
    } catch (error) {
      setFeedback({message: errorText(error), error: true});
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!busy && dirty && !stale) void save(fields);
  }

  if (!Array.isArray(current.presets)) return <section className="panel settings"><p className="notice">
    Restart the Arbiter daemon to use the updated settings board.</p></section>;

  return <section className="panel settings" aria-labelledby="settings-heading">
    <h2 className="visually-hidden" id="settings-heading">Settings</h2>
    <div className="settings-layout">
      <div>
      <form onSubmit={submit}>
        <fieldset className="settings-group" disabled={busy}>
          <legend>Scheduler rules · No model required</legend>
          <label className="phase-field">Preferred reservation length
            <select value={fields.preferred_phase_minutes} onChange={e => edit({preferred_phase_minutes: Number(e.target.value)})}>
              {Array.from(new Set([5, 10, 15, 30, 60, 120, fields.preferred_phase_minutes])).sort((a, b) => a - b).map(n =>
                <option key={n} value={n}>{n % 60 ? n === 1 ? '1 minute' : n + ' minutes' : n === 60 ? '1 hour' : n / 60 + ' hours'}</option>)}
            </select>
          </label>
          <label className="event-option"><input type="checkbox" checked={fields.auto_approve_inbox}
            onChange={e => edit({auto_approve_inbox: e.target.checked})}/>
            <span><strong>Automatically approve routine inbox reads</strong><small>Applies to new Arbiter inbox read requests.</small></span></label>
          <label className="event-option"><input type="checkbox" checked={fields.preserve_interactivity}
            onChange={e => edit({preserve_interactivity: e.target.checked})}/>
            <span><strong>Preserve machine interactivity</strong><small>Delay new reservations under CPU or memory pressure. GPU jobs also wait under graphics load or low VRAM on supported hardware. Running jobs keep their grants.</small></span></label>
        </fieldset>
        <fieldset className="settings-group" disabled={busy}>
          <legend>Operator · Requires a model</legend>
          <div className="model-fields">
            <label>Provider<select value={fields.provider} onChange={e => edit({provider: e.target.value})}>
              <option value="">Off</option><option value="codex">Codex</option><option value="claude">Claude</option><option value="pi">Pi</option>
              {current.custom_command && <option value="command">Configured command</option>}
            </select></label>
            <label>Model ID<input value={fields.model} maxLength={250} disabled={!fields.provider || fields.provider === 'command'}
              placeholder={fields.provider === 'command' ? 'Set by the configured command' : 'Provider default'}
              onChange={e => edit({model: e.target.value})}/></label>
          </div>
          {operatorOptions.map(([key, label, help]) =>
            <label className="event-option" key={key}><input type="checkbox" checked={fields[key]}
              disabled={!fields.provider || (key === 'approve_inbox' && fields.auto_approve_inbox)}
              onChange={e => edit({[key]: e.target.checked})}/>
              <span><strong>{label}</strong><small>{key === 'approve_inbox' && fields.auto_approve_inbox ?
                'New requests are handled by the automatic inbox rule.' : help}</small></span></label>)}
          {current.idle_check_minutes !== undefined && <label className="phase-field">Idle check after (minutes)
            <input type="number" min={0} max={1440} step={1} value={fields.idle_check_minutes ?? 0} disabled={!fields.provider}
              onChange={e => edit({idle_check_minutes: Number(e.target.value)})}/>
            <small>Set to 0 to turn off idle checks.</small>
          </label>}
          <label className="instructions">Custom instructions
            <textarea rows={3} maxLength={4000} disabled={!fields.provider} value={fields.instructions}
              placeholder="For example, prioritize short builds when several sessions are waiting."
              onChange={e => edit({instructions: e.target.value})}/>
          </label>
          <p className="settings-help">Instructions guide the model when it chooses among enabled actions.</p>
        </fieldset>
        <fieldset className="settings-group" disabled={busy}>
          <legend>Saved operator presets</legend>
          <p className="settings-help">Store the provider, model, actions, and instructions together. Save settings to apply your edits.</p>
          {fields.presets.length > 0 && <div className="preset-controls">
            <label>Saved preset<select value={selected?.name ?? ''} onChange={e => setSelectedName(e.target.value)}>
              <option value="">Choose a preset</option>
              {fields.presets.map(p => <option key={p.name}>{p.name}</option>)}
            </select></label>
            <button type="button" disabled={!selected || (selected.settings.provider === 'command' && !current.custom_command)}
              onClick={() => selected && edit(selected.settings)}>Load</button>
            <button type="button" disabled={!selected || !fields.provider} onClick={() => edit({presets: fields.presets.map(p =>
              p === selected ? {...p, settings: operatorFields(fields)} : p)})}>Update preset</button>
            <button type="button" disabled={!selected} onClick={() => {
              edit({presets: fields.presets.filter(p => p !== selected)}); setSelectedName('');
            }}>Remove</button>
          </div>}
          <div className="preset-controls">
            <label>New preset name<input maxLength={64} value={presetName} onChange={e => setPresetName(e.target.value)}/></label>
            <button type="button" disabled={!fields.provider || !presetName.trim() || fields.presets.length >= 32}
              onClick={savePreset}>Add preset</button>
          </div>
        </fieldset>
        {stale && <p className="notice" role="alert">Settings changed elsewhere. <button type="button" onClick={() => {setDraft(undefined); setFeedback(undefined);}}>Load current settings</button></p>}
        {feedback && <p className={feedback.error ? 'notice' : 'settings-result'} role={feedback.error ? 'alert' : 'status'}>{feedback.message}</p>}
        <div className="settings-actions">
          <button type="submit" className="primary" disabled={busy || !dirty || !!stale}>{busy ? 'Saving…' : 'Save settings'}</button>
          {current.overridden && <button type="button" disabled={busy || !!stale} onClick={() => void save(null)}>Use configuration file</button>}
          <small>{dirty ? 'Unsaved changes' : current.overridden ? 'Saved on this machine' : 'Using configuration file defaults'}</small>
        </div>
      </form>
      {children}
      </div>
      <aside className="appearance">
        <h3>Appearance</h3>
        <label>Board theme<select disabled defaultValue="observatory"><option value="observatory">Observatory · Dark</option></select></label>
        <p className="settings-help">Additional themes are planned.</p>
      </aside>
    </div>
  </section>;
}

const answerModes: readonly [AnswerMode, string][] = [
  ['manual', 'Manual'],
  ['rules', 'Rules'],
  ['judge', 'Judge'],
];
type AnswerFields = Pick<AnswerSummary, 'mode' | 'permission' | 'question' | 'board'>;

/** What Arbiter does when a session stops to ask its user something. */
export function AnswerSettings({current, onSaved}: {current: AnswerSummary; onSaved: () => void}) {
  const saved: AnswerFields = {mode: current.mode, permission: current.permission, question: current.question, board: current.board};
  const [draft, setDraft] = useState<AnswerFields>();
  const [commands, setCommands] = useState<{text: string; original: string[]}>();
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{message: string; error?: boolean}>();
  const fields = draft ?? saved;
  const commandText = commands?.text ?? (current.shared_commands ?? []).join('\n');
  const commandList = commandText.split('\n').map(line => line.trim()).filter(Boolean);
  const commandsChanged = commands && JSON.stringify(commandList) !== JSON.stringify(commands.original);
  const dirty = commandsChanged || JSON.stringify(fields) !== JSON.stringify(saved);
  const usesJudge = [fields.mode, fields.permission, fields.question].includes('judge');

  async function save(settings: AnswerFields | null) {
    setBusy(true);
    setFeedback(undefined);
    try {
      await api('/api/action', {action: 'save_answers', data: {settings, ...(settings && commandsChanged ?
        {shared_commands: commandList, expected_commands: commands.original} : {})}});
      setCommands(undefined);
      setDraft(undefined);
      setFeedback({message: settings ? 'Answer settings saved.' : 'Configuration file settings restored.'});
      onSaved();
    } catch (error) {
      setFeedback({message: errorText(error), error: true});
    } finally {
      setBusy(false);
    }
  }

  const choice = (key: 'permission' | 'question', label: string) => <label>{label}
    <select value={fields[key]} onChange={e => setDraft({...fields, [key]: e.target.value as AnswerMode | ''})}>
      <option value="">Same as the default</option>
      {answerModes.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
    </select></label>;

  return <form className="answer-settings" onSubmit={(event: FormEvent) => {event.preventDefault(); if (!busy && dirty) void save(fields);}}>
      <fieldset className="settings-group" disabled={busy}>
        <legend>Prompts and questions</legend>
        <p className="settings-help">Manual sends prompts to a person. Rules uses your configuration.
          Judge asks the operator model when no rule decides.</p>
        <div className="model-fields answer-fields">
          <label>Default
            <select value={fields.mode} onChange={e => setDraft({...fields, mode: e.target.value as AnswerMode})}>
              {answerModes.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
            </select></label>
          {choice('permission', 'Permission prompts')}
          {choice('question', 'Questions')}
        </div>
        {current.shared_commands && <label>Additional shared shell commands
          <textarea rows={3} value={commandText} onChange={e => setCommands({text: e.target.value,
            original: commands?.original ?? current.shared_commands ?? []})} placeholder="python -m unittest discover -q"/>
          <small>One exact command per line. Rules and Judge can approve these across providers in every project.
            Use config.toml for directory-specific rules.</small>
        </label>}
        <p className="settings-help answer-rule-count">{current.rules} {current.rules === 1 ? 'rule' : 'rules'} loaded</p>
        {usesJudge && !current.judge_available && <p className="notice">The judge needs an operator provider. Until one is chosen, these requests go to a person.</p>}
        <label className="event-option answer-board-option"><input type="checkbox" checked={fields.board} onChange={e => setDraft({...fields, board: e.target.checked})}/>
          <span><strong>Hold terminal prompts for the board</strong><small>Claude Code and Codex can wait up to {current.approval_wait_s} seconds
            for a board answer. Supported OpenCode prompts are available in both places.</small></span></label>
      </fieldset>
      {feedback && <p className={feedback.error ? 'notice' : 'settings-result'} role={feedback.error ? 'alert' : 'status'}>{feedback.message}</p>}
      <div className="settings-actions">
        <button type="submit" className="primary" disabled={busy || !dirty}>{busy ? 'Saving…' : 'Save answer settings'}</button>
        {current.overridden && <button type="button" disabled={busy} onClick={() => void save(null)}>Use configuration file</button>}
        <small>{dirty ? 'Unsaved changes' : current.overridden ? 'Saved on this machine' : 'Using configuration file defaults'}</small>
      </div>
    </form>;
}
