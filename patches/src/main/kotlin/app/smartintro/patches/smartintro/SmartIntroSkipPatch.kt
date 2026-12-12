package app.smartintro.patches.smartintro

import app.morphe.patcher.extensions.InstructionExtensions.addInstructions
import app.morphe.patcher.patch.patch
import app.morphe.patcher.patch.stringOption
import app.smartintro.patches.shared.Constants.COMPATIBILITY_YOUTUBE
import app.smartintro.patches.shared.Constants.COMPATIBILITY_YOUTUBE_MUSIC
import com.android.tools.smali.dexlib2.iface.instruction.OneRegisterInstruction

private const val EXTENSION_CLASS = "Lapp/smartintro/extension/SmartIntroSkipExtension;"
private const val SPONSOR_SEGMENT_ARRAY = "[Lapp/morphe/extension/shared/sponsorblock/objects/SponsorSegment;"

@Suppress("unused")
val smartIntroSkipPatch = patch(
    name = "Smart Intro Skip",
    description = "Automatically detects and skips unsubmitted self-promotion intros, Indian music label stings, and non-music dialogues when SponsorBlock has no intro segment, with optional brief start-of-track auto-mute. Apply together with Morphe's SponsorBlock patch.",
    default = true
) {
    compatibleWith(
        COMPATIBILITY_YOUTUBE_MUSIC,
        COMPATIBILITY_YOUTUBE
    )

    val backendUrlOption = stringOption(
        key = "backendUrl",
        default = "https://your-backend.example.com",
        title = "Smart Intro Backend URL",
        description = "HTTPS base URL of your Smart Intro Skipper backend (e.g. your Cloudflare Tunnel, Render, or Railway URL)."
    )

    val minConfidenceOption = stringOption(
        key = "minConfidence",
        default = "0.65",
        values = mapOf(
            "Balanced (0.65)" to "0.65",
            "Strict (0.78)" to "0.78",
            "Aggressive (0.55)" to "0.55"
        ),
        title = "Minimum detection confidence",
        description = "Only auto-skip intros detected with at least this confidence score (0.0 to 1.0)."
    )

    val fallbackCategoryOption = stringOption(
        key = "fallbackCategory",
        default = "music_offtopic",
        values = mapOf(
            "Music: Non-Music Section (music_offtopic)" to "music_offtopic",
            "Unpaid / Self Promotion (selfpromo)" to "selfpromo",
            "Intermission / Intro Animation (intro)" to "intro"
        ),
        title = "SponsorBlock category for smart skips",
        description = "Category assigned to AI/audio-detected intro segments so Morphe's SponsorBlock settings control auto-skip behavior."
    )

    val startMuteMsOption = stringOption(
        key = "startMuteMs",
        default = "900",
        values = mapOf(
            "900 ms (Recommended)" to "900",
            "600 ms (Short)" to "600",
            "1200 ms (Slow network)" to "1200",
            "Disabled (0 ms)" to "0"
        ),
        title = "Brief start-of-track auto-mute",
        description = "Silences the initial ~0.5s audio blip while SponsorBlock/Smart Intro checks and skips the intro. Unmutes immediately once the skip lands or if no intro is found."
    )

    extendWith("extensions/extension.mpe")

    execute {
        val backendUrl = (backendUrlOption.value ?: "https://your-backend.example.com").trim().trimEnd('/')
        val minConf = minConfidenceOption.value?.toDoubleOrNull()?.coerceIn(0.1, 1.0) ?: 0.65
        val fallbackCategory = (fallbackCategoryOption.value ?: "music_offtopic").trim()
        val startMuteMs = startMuteMsOption.value?.toLongOrNull()?.coerceIn(0L, 2500L) ?: 900L

        // 1. Bake patch option values into the extension getters.
        SmartIntroBackendUrlFingerprint.method.addInstructions(
            0,
            """
                const-string v0, "$backendUrl"
                return-object v0
            """
        )

        val confHex = java.lang.Long.toHexString(minConf.toRawBits())
        SmartIntroMinConfidenceFingerprint.method.addInstructions(
            0,
            """
                const-wide v0, 0x${confHex}L
                return-wide v0
            """
        )

        SmartIntroFallbackCategoryFingerprint.method.addInstructions(
            0,
            """
                const-string v0, "$fallbackCategory"
                return-object v0
            """
        )

        val muteHex = java.lang.Long.toHexString(startMuteMs)
        SmartIntroStartMuteMsFingerprint.method.addInstructions(
            0,
            """
                const-wide v0, 0x${muteHex}L
                return-wide v0
            """
        )

        // 2. Hook SBRequester.getSegments(String videoId, List chapters) right before return-object.
        val getSegmentsMethod = SBRequesterGetSegmentsFingerprint.method
        val returnIndex = SBRequesterGetSegmentsFingerprint.instructionMatches.last().index
        val returnInstruction = getSegmentsMethod.implementation!!.instructions.elementAt(returnIndex) as OneRegisterInstruction
        val resultReg = returnInstruction.registerA

        getSegmentsMethod.addInstructions(
            returnIndex,
            """
                invoke-static { p0, v$resultReg }, $EXTENSION_CLASS->augmentSegments(Ljava/lang/String;[Ljava/lang/Object;)[Ljava/lang/Object;
                move-result-object v$resultReg
                check-cast v$resultReg, $SPONSOR_SEGMENT_ARRAY
            """
        )

        // 3. Hook SegmentPlaybackController.setCurrentVideoId(String) & setVideoTime(long) for brief start auto-mute.
        SegmentPlaybackSetVideoIdFingerprint.method.addInstructions(
            0,
            """
                invoke-static { p0 }, $EXTENSION_CLASS->onVideoChanged(Ljava/lang/String;)V
            """
        )

        SegmentPlaybackSetVideoTimeFingerprint.method.addInstructions(
            0,
            """
                invoke-static { p0, p1 }, $EXTENSION_CLASS->onVideoTime(J)V
            """
        )
    }
}
