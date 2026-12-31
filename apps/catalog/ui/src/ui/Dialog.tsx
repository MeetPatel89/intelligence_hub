import { createContext, useContext, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Button, Field, IconButton, Toolbar } from "./index";
import { X } from "./icons";

export function Dialog({ title, onClose, children, wide, descriptionId }: {
  title: string; onClose: () => void; children: ReactNode; wide?: boolean; descriptionId?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const startedOutside = useRef(false);

  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    dialog.querySelector<HTMLElement>("[data-dialog-focus]")?.focus();
    return () => dialog.close();
  }, []);

  return <dialog ref={ref} className={wide ? "dialog wide" : "dialog"} aria-labelledby={titleId} aria-describedby={descriptionId}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onPointerDown={event => { startedOutside.current = event.target === event.currentTarget; }}
    onClick={event => { if (startedOutside.current && event.target === event.currentTarget) onClose(); }}>
    <div className="dialog-content">
      <header className="dialog-head">
        <h2 id={titleId}>{title}</h2>
        <IconButton label="Close" onClick={onClose}><X aria-hidden="true" /></IconButton>
      </header>
      {children}
    </div>
  </dialog>;
}

type ConfirmOptions = { title: string; message: string; action?: string; destructive?: boolean };
type PromptOptions = { title: string; label: string; message?: string; initial?: string; multiline?: boolean; maxLength?: number; action?: string };
type DialogRequest =
  | { type: "confirm"; options: ConfirmOptions; resolve: (result: boolean) => void }
  | { type: "prompt"; options: PromptOptions; resolve: (result: string | null) => void };

const DialogContext = createContext<{
  confirm: (options: ConfirmOptions) => Promise<boolean>;
  prompt: (options: PromptOptions) => Promise<string | null>;
} | null>(null);

export function useDialogs() {
  const dialogs = useContext(DialogContext);
  if (!dialogs) throw new Error("useDialogs requires DialogProvider");
  return dialogs;
}

export function DialogProvider({ children }: { children: ReactNode }) {
  const nextId = useRef(0);
  const [requests, setRequests] = useState<(DialogRequest & { id: number })[]>([]);
  const enqueue = (request: DialogRequest) => {
    const item = { ...request, id: nextId.current++ };
    setRequests(items => [...items, item]);
  };
  const descriptionId = useId();
  const request = requests[0];
  const finish = (value: string | null) => {
    if (request.type === "prompt") request.resolve(value);
    else request.resolve(value !== null);
    setRequests(items => items.filter(item => item.id !== request.id));
  };

  return <DialogContext.Provider value={{
    confirm: options => new Promise(resolve => enqueue({ type: "confirm", options, resolve })),
    prompt: options => new Promise(resolve => enqueue({ type: "prompt", options, resolve })),
  }}>
    {children}
    {request && <Dialog key={request.id} title={request.options.title} onClose={() => finish(null)}
      descriptionId={request.options.message ? descriptionId : undefined}>
      {request.options.message && <p id={descriptionId}>{request.options.message}</p>}
      <form className="stack" onSubmit={event => {
        event.preventDefault();
        finish(request.type === "prompt" ? String(new FormData(event.currentTarget).get("value")) : "");
      }}>
        {request.type === "prompt" && <Field label={request.options.label}>
          {request.options.multiline ? <textarea data-dialog-focus name="value" defaultValue={request.options.initial} maxLength={request.options.maxLength} rows={4} />
            : <input data-dialog-focus name="value" defaultValue={request.options.initial} maxLength={request.options.maxLength} />}
        </Field>}
        <Toolbar className="dialog-actions">
          <Button data-dialog-focus={request.type === "confirm" ? "" : undefined} onClick={() => finish(null)}>Cancel</Button>
          <Button type="submit" variant={request.type === "confirm" && request.options.destructive ? "danger" : "primary"}>
            {request.options.action || (request.type === "confirm" ? "Confirm" : "OK")}
          </Button>
        </Toolbar>
      </form>
    </Dialog>}
  </DialogContext.Provider>;
}
