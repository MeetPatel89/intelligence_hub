// What one person's own requests run on: the deployment's chat model, or their GitHub Copilot. The sidebar's
// footer names it and opens this dialog. The embedding model is the deployment's and is only named here.
import { useEffect, useId, useState } from "react";
import { api } from "../api";
import { useApp } from "../state";
import { Alert, Button, Field, Toolbar } from "../ui";
import { Dialog } from "../ui/Dialog";
import { RefreshCw } from "../ui/icons";
import { Choice } from "../pages/dictionary/Check";

type CopilotModel = {
  id: string; name: string; input_usd: number | null; output_usd: number | null; usable: boolean; why: string | null;
};
// `how`: the sign-in of the machine the app runs on, or the GitHub account this person connected on a server.
type Copilot = { how: "machine" | "connect"; signed_in: boolean; login: string | null; models: CopilotModel[]; why?: string };
/** How coming back from GitHub went, as the address the app was returned to says it. */
export type Returned = { outcome: string };

// What the server says of a return that connected nothing. Only these words are read from the address.
const NOT_CONNECTED: Record<string, string> = {
  declined: "GitHub did not authorize this app, so nothing was connected.",
  "someone-else": "This authorization was started by someone else, so nothing was connected. Connect again as yourself.",
  expired: "This authorization took longer than ten minutes, or did not start here. Connect again.",
  refused: "GitHub refused the authorization, so nothing was connected. Connect again.",
  unreachable: "GitHub did not answer this server, so nothing was connected. Try again in a moment.",
};

/** Read how Connect went from the address and take it out, so a reload does not say it again. */
export function takeReturned(): Returned | null {
  const query = new URLSearchParams(window.location.search);
  const outcome = query.get("copilot");
  if (!outcome) return null;
  window.history.replaceState(null, "", window.location.pathname + window.location.hash);
  return { outcome };
}
// `provider_name`: what the provider's plug-in says it is called. The UI keeps no list of providers.
type Embedding = { model: string | null; provider: string | null; provider_name?: string | null; local: boolean };

const usd = (amount: number) => "$" + amount.toFixed(2);

/** What a million tokens cost, as GitHub lists it (one credit is one cent). */
export function priceText(model: CopilotModel) {
  return model.input_usd == null || model.output_usd == null ? "no listed price"
    : `${usd(model.input_usd)} in, ${usd(model.output_usd)} out`;
}

/** Where a question goes to be searched: the same for everyone, whatever they chose for chat. */
export function embeddingText(embedding: Embedding) {
  if (!embedding.model) return "This deployment has no embedding model, so search finds cards by their words alone.";
  if (embedding.local) return `Search uses ${embedding.model}, which runs inside this server: your question is sent nowhere to be searched.`;
  const provider = embedding.provider_name || embedding.provider;
  return `Search uses ${embedding.model}: your question is also sent to ${provider} to be embedded, on this deployment's account.`;
}

export function ChatModelDialog({ onClose, returned }: { onClose: () => void; returned?: Returned | null }) {
  const { status, refreshAll, toast } = useApp();
  const chat = status.chat;
  const [provider, setProvider] = useState<string>(returned && chat.copilot.offered ? "copilot" : chat.choice.provider);
  const [model, setModel] = useState<string>(chat.choice.model || "");
  const [copilot, setCopilot] = useState<Copilot | null>(null);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const describedBy = useId();
  const own = provider === "copilot";

  const askCopilot = () => {
    setAsking(true);
    setError(null);
    api.get("/api/me/chat/copilot").then(setCopilot, e => setError(e.message)).finally(() => setAsking(false));
  };
  useEffect(() => {
    if (own && !copilot) askCopilot();
  }, [own]);

  // Connect leaves the app for GitHub, which returns the person here: see `takeReturned`.
  const connect = async () => {
    setLeaving(true);
    setError(null);
    try {
      window.location.assign((await api.post("/api/me/copilot/connect")).url);
    } catch (e: any) {
      setError(e.message);
      setLeaving(false);
    }
  };
  const disconnect = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.delete("/api/me/copilot");
      refreshAll();
      toast(chat.deployment.model ? `Your GitHub Copilot is disconnected. Your requests run on ${chat.deployment.model}.`
        : "Your GitHub Copilot is disconnected. Your requests no longer use a model.");
      onClose();
    } catch (e: any) {
      setError(e.message);
      setSaving(false);
    }
  };

  const listed = copilot?.models.find(item => item.id === model);
  const ready = !own || !!(copilot?.signed_in && listed?.usable);
  const unchanged = provider === chat.choice.provider && (!own || model === chat.choice.model);
  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.put("/api/me/chat", own ? { provider, model } : { provider });
      refreshAll();
      toast(own ? `Your requests now run on ${listed?.name || model}, on your GitHub Copilot.`
        : chat.deployment.model ? `Your requests now run on ${chat.deployment.model}.` : "Your requests no longer use a model.");
      onClose();
    } catch (e: any) {
      setError(e.message);
      setSaving(false);
    }
  };

  return <Dialog title="Your model" onClose={onClose} wide descriptionId={describedBy}>
    <form className="stack" onSubmit={event => { event.preventDefault(); if (ready && !unchanged) save(); }}>
      <p id={describedBy}>What your own questions and requests to the assistant run on. Your choice changes nobody else's.</p>
      <fieldset className="choice-group" disabled={saving}>
        <legend>Run my requests on</legend>
        <div className="choice-cards">
          <Choice name="chat-provider" checked={!own} onChange={() => setProvider("deployment")} title="This deployment's model">
            <span className="choice-note">{chat.deployment.model
              ? <>{chat.deployment.model}, on this deployment's account.</>
              : "None is configured: questions are planned by rules, and the assistant is off."}</span>
          </Choice>
          <Choice name="chat-provider" checked={own} disabled={!chat.copilot.offered} onChange={() => setProvider("copilot")}
            title="My GitHub Copilot">
            <span className="choice-note">{chat.copilot.offered
              ? "A model of your own Copilot subscription. Your prompts go to GitHub Copilot and use your credits."
              : chat.copilot.reason}</span>
          </Choice>
        </div>
      </fieldset>
      {own && <div className="stack" aria-live="polite">
        {asking && <p className="muted" role="status">Asking GitHub Copilot… The first time on a machine this can take a minute.</p>}
        {returned && returned.outcome !== "connected" && !copilot?.signed_in && <Alert tone="danger" role="alert">
          {NOT_CONNECTED[returned.outcome] || "Your GitHub Copilot was not connected."}
        </Alert>}
        {copilot && !copilot.signed_in && !asking && copilot.how === "machine" && <Alert>
          GitHub Copilot is not signed in on this machine. Run <code>copilot login</code> in a terminal, then check again.
          <Toolbar><Button size="small" onClick={askCopilot}><RefreshCw aria-hidden="true" />Check again</Button></Toolbar>
        </Alert>}
        {copilot && !copilot.signed_in && !asking && copilot.how === "connect" && <Alert>
          {copilot.why || "Your GitHub Copilot is not connected."} Connecting takes you to GitHub to authorize this app and
          brings you back here. The app keeps your GitHub token encrypted and uses it for your own requests only.
          <Toolbar><Button size="small" variant="primary" data-dialog-focus disabled={leaving} onClick={connect}>
            {leaving ? "Going to GitHub…" : "Connect GitHub Copilot"}</Button></Toolbar>
        </Alert>}
        {copilot?.signed_in && <Field label={`Model (signed in as ${copilot.login})`}
          hint="Prices are GitHub's, in US dollars for a million tokens. They are charged to your subscription as credits.">
          {hintId => <select data-dialog-focus aria-describedby={hintId} value={model} disabled={saving}
            onChange={event => setModel(event.target.value)}>
            <option value="" disabled>Choose a model</option>
            {copilot.models.map(item => <option key={item.id} value={item.id} disabled={!item.usable}>
              {item.name} ({item.usable ? priceText(item) : item.why})
            </option>)}
            {model && !listed && <option value={model} disabled>{model} (no longer listed)</option>}
          </select>}
        </Field>}
        {copilot?.signed_in && copilot.how === "connect" && <Toolbar>
          <span className="muted">Connected to GitHub as {copilot.login || "your account"}.</span>
          <Button size="small" disabled={saving} onClick={disconnect}>Disconnect</Button>
        </Toolbar>}
      </div>}
      {error && <Alert tone="danger" role="alert">{error}
        {own && !copilot && <Toolbar><Button size="small" onClick={askCopilot}><RefreshCw aria-hidden="true" />Try again</Button></Toolbar>}
      </Alert>}
      <section className="chat-where" aria-label="Where your text goes">
        <h3>Where your text goes</h3>
        <ul className="choice-points">
          <li>{own ? "Your prompts, and what the app shows the model to answer them, go to GitHub Copilot and are billed to your subscription."
            : chat.deployment.model ? `Your prompts, and what the app shows the model to answer them, go to ${chat.deployment.model} on this deployment's account.`
            : "No chat model is sent anything."}</li>
          <li>{embeddingText(chat.embedding)} It is set for the whole deployment and cannot be changed here.</li>
        </ul>
      </section>
      <Toolbar className="dialog-actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={!ready || unchanged || saving}>{saving ? "Saving…" : "Use this model"}</Button>
      </Toolbar>
    </form>
  </Dialog>;
}
