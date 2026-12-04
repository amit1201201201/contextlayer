import { useOutletContext } from 'react-router-dom'
import { ProductPlayground } from '../lake/ProductPlayground'
import { GraphSandbox } from './GraphSandbox'

/**
 * Ask this product a question **as a named consumer**.
 *
 * Asking as yourself is not offered, and that is not a limitation to work
 * around: a run is recorded against a grant, and a grant belongs to a consumer.
 * An answer produced under nobody's grant proves nothing about what a consumer
 * would actually receive — different masking, different scope, different
 * answer — so the platform declines to produce one.
 */
export function ProductPlaygroundTab() {
  const { productId, overview } = useOutletContext<any>()

  // A CONTEXT GRAPH IS TESTED DIFFERENTLY, so it gets its own sandbox.
  //
  // The playground below asks through a consumer's grant and runs the hybrid
  // path — governed retrieval over passages, SQL planning, masking. A product
  // compiling into Neo4j has none of that to exercise: its graph holds what the
  // estate MEANS and where the data lives, deliberately not the rows, so
  // "answer this from the passages" tests nothing that product does.
  //
  // Branched here rather than inside `ProductPlayground` or `hybrid.ask`. Those
  // are what every other product depends on and what a consumer contract pins
  // down; putting a condition inside them would make the OKF path carry a
  // branch it has no interest in, on the one endpoint whose behaviour must not
  // move. A product on any other method reaches exactly the component it
  // always did.
  if (overview?.product?.compilation_method === 'neo4j_graphrag') {
    return <GraphSandbox productId={productId} />
  }
  // `lakeId` so the bar can show the models this product is actually bound
  // to. `scopeModels` is keyed by lake with the product as a narrowing
  // parameter, and the playground had no way to reach it.
  return (
    <ProductPlayground
      productId={productId}
      lakeId={overview?.product?.lake?.id}
    />
  )
}
