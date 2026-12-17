package shiba.delivery

import com.cloudbees.groovy.cps.NonCPS
import groovy.json.JsonSlurperClassic

/** The pinned adapter supplies the expected registry, job and non-root user.
 * A readback is evidence of this candidate only, never permission to deploy. */
final class CandidateEvidence {
    private CandidateEvidence() {}

    @NonCPS
    static String image(String ref, String registry, String product, String branch, String version, Map run) {
        if (!(registry ==~ /[a-z0-9.-]+(:[1-9][0-9]{0,4})?/) ||
                !(product ==~ /[a-z][a-z0-9-]{1,62}/) || !(branch ==~ /[a-z][a-z0-9-]{0,62}/) ||
                !(version ==~ /[0-9]{1,10}\.[0-9]{1,10}\.[0-9]{1,10}/) ||
                run.job != product+'/'+branch || !(run.build.toString() ==~ /[1-9][0-9]*/)) {
            throw new IllegalStateException('Wrong candidate scope')
        }
        String prefix = "IMAGE_REF=$registry/$product/$branch/$version:$run.build\n" +
                "APP_NAME=$product\nBRANCH=$branch\nAPP_VERSION=$version\n" +
                "BUILD_NUMBER=$run.build\nIMAGE_DIGEST="
        if (!ref.startsWith(prefix) || !(ref.substring(prefix.length()) ==~ /sha256:[a-f0-9]{64}\n/)) {
            throw new IllegalStateException('Wrong Harbor readback')
        }
        return ref.substring(prefix.length()).trim()
    }

    @NonCPS
    static void runtime(String raw, String observed, String digest, Map actual, String handoff, String user) {
        def receipt = new JsonSlurperClassic().parseText(observed)
        def proof = new JsonSlurperClassic().parseText(raw)
        def load = proof.isolated_load
        if (!(digest ==~ /sha256:[a-f0-9]{64}/) || !(handoff ==~ /[a-f0-9]{64}/) ||
                !(user ==~ /[1-9][0-9]*:[1-9][0-9]*/) || receipt.image_digest != digest ||
                receipt.status != 'CANDIDATE_READ_BACK' || receipt.handoff_sha256 != handoff ||
                receipt.queue != actual.queue || proof.job != actual.job || proof.build != actual.build ||
                proof.commit != actual.commit || proof.library != actual.library ||
                proof.candidate.manifest != digest || load.manifest != digest ||
                load.binary_verified != true || load.bootstrap_empty != true || load.health != 'PASS' ||
                load.shutdown != 'PASS' || load.cleanup != 'PASS' || load.status != 'PASS' ||
                load.user != user || load.host_mounts != 0 || load.network != 'none' ||
                load.exit_code != 0 || load.oom_killed != false) {
            throw new IllegalStateException('Runtime evidence does not match the uploaded candidate')
        }
    }
}
