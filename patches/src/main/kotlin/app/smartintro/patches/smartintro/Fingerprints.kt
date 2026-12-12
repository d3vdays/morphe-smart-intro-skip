package app.smartintro.patches.smartintro

import app.morphe.patcher.Fingerprint
import app.morphe.patcher.opcode
import com.android.tools.smali.dexlib2.AccessFlags
import com.android.tools.smali.dexlib2.Opcode

/**
 * Matches Morphe's shared SponsorBlock segment fetcher:
 *   app.morphe.extension.shared.sponsorblock.requests.SBRequester.getSegments(String, List)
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

/**
 * Matches Morphe's shared SponsorBlock playback controller track-change hook.
 */
object SegmentPlaybackSetVideoIdFingerprint : Fingerprint(
    definingClass = "Lapp/morphe/extension/shared/sponsorblock/SegmentPlaybackController;",
    name = "setCurrentVideoId",
    accessFlags = listOf(AccessFlags.PUBLIC, AccessFlags.STATIC),
    returnType = "V",
    parameters = listOf("Ljava/lang/String;")
)

/**
 * Matches Morphe's shared SponsorBlock playback controller time-update hook.
 */
object SegmentPlaybackSetVideoTimeFingerprint : Fingerprint(
    definingClass = "Lapp/morphe/extension/shared/sponsorblock/SegmentPlaybackController;",
    name = "setVideoTime",
    accessFlags = listOf(AccessFlags.PUBLIC, AccessFlags.STATIC),
    returnType = "V",
    parameters = listOf("J")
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

object SmartIntroStartMuteMsFingerprint : Fingerprint(
    definingClass = "Lapp/smartintro/extension/SmartIntroSkipExtension;",
    name = "getStartMuteMs",
    accessFlags = listOf(AccessFlags.PRIVATE, AccessFlags.STATIC),
    returnType = "J",
    parameters = listOf()
)
