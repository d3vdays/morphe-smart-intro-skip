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
    description = "Automatically detects and skips unsubmitted self-promotion intros, Indian music label stings, and non-music dialogues when SponsorBlock has no intro segment. Apply together with Morphe's SponsorBlock patch.",
    default = true
) {
    compatibleWith(
        COMPATIBILITY_YOUTUBE_MUSIC,
        COMPATIBILITY_YOUTUBE
    )

    val backendUrlOption = stringOption(
        key = "backendUrl",
        default = "http://127.0.0.1:8787",
        title = "Smart Intro Backend URL",
        description = "Base URL of your Smart Intro Skipper backend (e.g. https://your-server.example.com or http://192.168.1.50:8787)."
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

    extendWith("extensions/extension.mpe")

    execute {
        val backendUrl = (backendUrlOption.value ?: "http://127.0.0.1:8787").trim().trimEnd('/')
        val minConf = minConfidenceOption.value?.toDoubleOrNull()?.coerceIn(0.1, 1.0) ?: 0.65
        val fallbackCategory = (fallbackCategoryOption.value ?: "music_offtopic").trim()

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
    }
}
