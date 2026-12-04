/**
 * Logos for the stores a product can compile its meaning into.
 *
 * Source: github.com/glincker/thesvg (MIT), downloaded rather than hotlinked.
 *
 * FOUR FILES, SELF-CONTAINED. These are METHOD marks — what a product compiles
 * INTO — and they are rendered as plain `<img>` on the Methods cards. Connector
 * logos are a different job with a different resolver (`BrandMark`, keyed off
 * the stored `connector_kind`), and the two are kept apart rather than sharing
 * files, because a shared asset folder is what let PostgreSQL end up with two
 * different marks in the product in the first place.
 *
 * `okf_files` carries GOOGLE'S mark, and that attribution is real rather than
 * decorative: the Open Knowledge Format is Google's, and this platform's
 * authoring rules are adapted from their reference agent under Apache 2.0 —
 * recorded in `graph/authoring.py` and `api/steward_surfaces.py`. Verified in
 * the source before the logo went on; a vendor mark is a factual claim.
 */
import postgres from './postgres.svg'
import apache from './apache.svg'
import google from './google.svg'
import neo4j from './neo4j.svg'

const LOGOS: Record<string, string> = {
  neo4j_graphrag: neo4j,
  fuseki_rdf: apache, // Apache Jena Fuseki
  pg_edges: postgres,
  okf_files: google, // Google Open Knowledge Format
}

export function methodLogo(key?: string | null): string | undefined {
  if (!key) return undefined
  return LOGOS[String(key).toLowerCase()]
}
