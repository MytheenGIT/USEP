import { Link, paths } from "../../app/router";
import { GraphDto, GraphNodeDto } from "../../shared/api/types";
import { Badge } from "../../shared/ui";
import { conceptColor } from "./colors";
import { edgesOf, nameOf } from "./graphModel";

const LONG_TEXT = new Set(["patch", "description", "body", "message"]);

/** A property as text: lists of records (commits, comments, reviews) become one short line each. */
function Value({ name, value }: { name: string; value: unknown }) {
  if (Array.isArray(value) && value.some((x) => x && typeof x === "object")) {
    return (
      <ul className="prop-list">
        {value.slice(0, 50).map((item, i) => (
          <li key={i}>{Object.entries(item as Record<string, unknown>).filter(([, x]) => x != null && typeof x !== "object").slice(0, 4).map(([k, x]) => `${k}: ${String(x).slice(0, 160)}`).join(" · ")}</li>
        ))}
        {value.length > 50 && <li className="muted">{value.length - 50} more not shown</li>}
      </ul>
    );
  }
  if (LONG_TEXT.has(name) && typeof value === "string") return <pre className="code-box">{value}</pre>;
  if (Array.isArray(value)) return <>{value.join(", ")}</>;
  return <>{value == null ? "—" : String(value)}</>;
}

/** Opens one changed file's whole text. Fetched only on request, so the graph itself stays small. */
function FileContent({ configId, blobSha }: { configId: string; blobSha: string }) {
  const { session, guard } = useSession();
  const [file, setFile] = useState<FileText | null>(null);
  const [error, setError] = useState<string | null>(null);
  const open = async () => {
    try {
      setFile(await guard(api.getFile(session.token, configId, blobSha)));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load the file.");
    }
  };
  if (!file) return <><Button onClick={open}>Show file text</Button>{error && <ErrorMessage>{error}</ErrorMessage>}</>;
  return file.content ? <pre className="code-box">{file.content}</pre> : <p className="muted">No text: {file.content_skipped ?? "not stored"}.</p>;
}

export function NodeDetails({ graph, node, onSelect, configId }: { graph: GraphDto; node: GraphNodeDto | null; onSelect: (id: string) => void; configId?: string }) {
  if (!node) return <aside className="details" aria-label="Details"><p className="muted">Select a node to see its details.</p></aside>;
  const edges = edgesOf(graph, node.id);
  return (
    <aside className="details" aria-label="Details">
      <h3>{node.name}</h3>
      <p className="row-gap">
        <span className="dot" style={{ background: conceptColor(node.concept) }} aria-hidden="true" /> {node.concept}
        {node.labels.map((l) => <Badge key={l}>{l}</Badge>)}
      </p>
      {configId && <p className="small"><Link to={paths.ontology(configId, node.concept)}>Concept: {node.concept} (open its definition)</Link></p>}
      <dl className="kv">
        <div><dt>Source</dt><dd>{node.source_system ?? "—"} {node.source_id ?? ""}</dd></div>
        <div><dt>Ontology version</dt><dd>{node.ontology_version ?? "—"}</dd></div>
        {node.confidence != null && <div><dt>Confidence (inferred)</dt><dd>{node.confidence}</dd></div>}
        {Object.entries(node.properties).map(([k, v]) => (
          <div key={k}><dt>{k}</dt><dd className="wrap"><Value name={k} value={v} /></dd></div>
        ))}
      </dl>
      {node.concept === "CodeFile" && node.properties.has_content === true && typeof node.properties.blob_sha === "string" && (
        <FileContent configId={graph.configuration_id} blobSha={node.properties.blob_sha} />
      )}
      <h4>Relationships</h4>
      {edges.length === 0 ? <p className="muted small">None.</p> : (
        <ul className="rel-list">
          {edges.map((e) => {
            const out = e.source === node.id;
            const other = out ? e.target : e.source;
            return (
              <li key={e.id}>
                {out ? <>{e.relation} → </> : <>← {e.relation} from </>}
                <button className="link" onClick={() => onSelect(other)}>{nameOf(graph, other)}</button>
                <span className="muted"> ({e.confidence})</span>
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}
