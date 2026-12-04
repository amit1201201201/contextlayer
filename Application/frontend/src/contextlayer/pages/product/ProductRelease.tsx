import { useOutletContext } from 'react-router-dom'
import { GitCommitVertical, Lock } from 'lucide-react'
import { Section } from '../../components/ui'
import { DevStatus } from '../lake/DevStatus'
import { ReleaseTrack } from '../lake/ReleaseTrack'

/**
 * Release, at the level it actually belongs to.
 *
 * A lake has no environments and never ships; a **product** does.
 *
 * **Releasing means UAT.** Dev is not a release — it is the working state a
 * product is in while it is being built, entered by approving the Atlas (which
 * compiles and publishes in the same act) and read by the Playground. So Dev
 * appears here as a reported state, not a gate: the standalone "publish to Dev"
 * approval that used to sit at the top of this screen asked the same person for
 * a fourth consecutive sign-off on work they had just approved, and the backend
 * had already performed it.
 *
 * Promotion to Prod is deliberately NOT here. It belongs to Operations, which is
 * the console that runs releases — and it is the one decision on this path that
 * a second person should be making.
 */
export function ProductRelease() {
  const { productId, overview, reload } = useOutletContext<any>()
  const name = overview?.product?.name

  return (
    <div className="space-y-5">
      {/* The method decides what the Dev gate IS. For OKF the Atlas
          approval compiles and publishes as one act; a graph product has
          no Atlas, so the publish step has to be offered to it. */}
      <DevStatus
        productId={productId}
        method={overview?.product?.compilation_method}
        onChanged={reload}
      />
      <ReleaseTrack productId={productId} />
    </div>
  )
}
