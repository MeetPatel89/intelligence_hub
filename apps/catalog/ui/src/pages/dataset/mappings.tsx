import { useEffect, useState } from "react";
import { Button, LoadState } from "../../ui";
import { useDialogs } from "../../ui/Dialog";
import { useApp, useWhole } from "../../state";
import { VocabEditor } from "../../VocabEditor";
import { LONG_LIST, mappingFromProfile, profileField, unmappedValues, type Profile } from "../../valueMappings";

/** The values a field holds, re-read when the field's definition or the dataset's rows change. */
export function useProfile(kind: string, d: any, field: any) {
  const { model, csId } = useApp();
  const [state, setState] = useState<{ profile: Profile | null; error: string }>({ profile: null, error: "" });
  const key = JSON.stringify([field?.name, field?.expression, field?.lookup, d.filter ?? null, !!d.distinct, d.source, d.dialect, csId]);
  useEffect(() => {
    if (!field) return;
    let live = true;
    setState({ profile: null, error: "" });
    const timer = setTimeout(() => profileField(model, kind, d, field.name, csId)
      .then(profile => { if (live) setState({ profile, error: "" }); })
      .catch(e => { if (live) setState({ profile: null, error: e.message }); }), 250);
    return () => { live = false; clearTimeout(timer); };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  return state;
}

/** Create a value mapping from a field's values and attach it to the field in the page draft (saved with the dataset). */
export function useCreateMapping(kind: string, d: any, setD: (fn: (draft: any) => any) => void) {
  const { model, csId, edit, user, toast } = useApp();
  const { confirm } = useDialogs();
  const [busy, setBusy] = useState("");
  const create = async (field: any, known?: Profile | null) => {
    setBusy(field.name);
    try {
      const profile = known || await profileField(model, kind, d, field.name, csId);
      if (!profile.top_values.some(v => v.value !== null && v.value !== "")) {
        toast(`${field.label} has no values in the data yet`, "err");
        return;
      }
      if (profile.distinct > LONG_LIST && !await confirm({ title: "Many distinct values", action: "Create anyway",
        message: `${field.label} has ${profile.distinct.toLocaleString()} distinct values. A value mapping suits a short list of codes. `
          + `Create it with the ${Math.min(profile.distinct, profile.top_values.length)} most common?` })) return;
      const body = mappingFromProfile(model, d, field, profile);
      await edit("value_mapping", body.name, body, `Create value mapping ${body.label} from ${field.label}`,
        { needs_confirmation_by: user.role === "business_owner" ? null : "business_owner" });
      setD(draft => ({ ...draft, fields: draft.fields.map((f: any) => f.name === field.name ? { ...f, value_mapping: body.name } : f) }));
    } catch (e: any) {
      if (!e.status) toast(e.message, "err"); // edit() already reported API errors
    } finally { setBusy(""); }
  };
  return { create, busy };
}

/** A field's mapping with the data beside it: rows per code, and codes the data holds that it does not list. */
export function MappedValues({ field, profile, error }: { field: any; profile: Profile | null; error: string }) {
  const mapping = useWhole("value_mapping", field.value_mapping);
  if (mapping === undefined) return <LoadState label="Loading values…" />;
  if (!mapping) return <p className="err-text small">Value mapping {field.value_mapping} is not in this change set.</p>;
  const counts = profile ? Object.fromEntries(profile.top_values.map(v => [String(v.value), v.count])) : undefined;
  return <>
    {!profile && (error ? <p className="small muted">Values in the data could not be read: {error}</p> : <LoadState label="Reading values…" />)}
    <VocabEditor vocabId={field.value_mapping} embedded counts={counts} unmapped={unmappedValues(mapping, profile)} />
  </>;
}

export function CreateMappingButton({ field, busy, onCreate }: { field: any; busy: string; onCreate: () => void }) {
  return <Button size="small" disabled={!!busy} onClick={onCreate}>
    {busy === field.name ? "Creating…" : "Create from this field's values"}
  </Button>;
}
