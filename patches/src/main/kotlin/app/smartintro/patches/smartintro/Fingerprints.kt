package app.smartintro.patches.smartintro

import app.morphe.patcher.Fingerprint
import app.morphe.patcher.opcode
import com.android.tools.smali.dexlib2.AccessFlags
import com.android.tools.smali.dexlib2.Opcode

/**
 * Matches Morphe's shared SponsorBlock segment fetcher:
 *   app.morphe.extension.shared.sponsorblock.requests.SBRequester.getSegments(String, List)
 *
 * Because this targets Morphe's own unobfuscated extension class, it works across
 * both YouTube and YouTube Music and survives Google app obfuscation updates.
 */
object SBRequesterGetSegmentsFingerprint : Fingerprint(
    definingClass = "Lapp/morphe/extension/shared/sponsorblock/requests/SBRequester;",
    name = "getSegments",
    accessFlags = listOf(AccessFlags.PUBLIC, AccessFlags.STATIC),
    returnType = "[Lapp/morphe/extension/shared/sponsorblock/objects/SponsorSegment;",
    parameters = listOf("Ljava/lang/String;", "Ljava/util/List;"),
    filters = listOf(
        opcode(Opcode.RETURN_OBJECT)
    )
)

object SmartIntroBackendUrlFingerprint : Fingerprint(
    definingClass = "Lapp/smartintro/extension/SmartIntroSkipExtension;",
    name = "getBackendUrl",
    accessFlags = listOf(AccessFlags.PRIVATE, AccessFlags.STATIC),
    returnType = "Ljava/lang/String;",
    parameters = listOf()
)

object SmartIntroMinConfidenceFingerprint : Fingerprint(
    definingClass = "Lapp/smartintro/extension/SmartIntroSkipExtension;",
    name = "getMinConfidence",
    accessFlags = listOf(AccessFlags.PRIVATE, AccessFlags.STATIC),
    returnType = "D",
    parameters = listOf()
)

object SmartIntroFallbackCategoryFingerprint : Fingerprint(
    definingClass = "Lapp/smartintro/extension/SmartIntroSkipExtension;",
    name = "getFallbackCategory",
    accessFlags = listOf(AccessFlags.PRIVATE, AccessFlags.STATIC),
    returnType = "Ljava/lang/String;",
    parameters = listOf()
)
