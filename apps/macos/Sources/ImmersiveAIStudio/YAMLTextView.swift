import AppKit
import SwiftUI

/// A request to put the caret at a UTF-16 offset (from an issue click). A new id triggers a new move.
struct CaretRequest: Equatable {
    let id = UUID()
    let utf16Offset: Int
}

/// Plain-text YAML editor on `NSTextView`. Smart quotes, dashes and text replacement are turned off:
/// they would silently change the YAML. `NSTextView` gives direct control over them, over undo and over
/// the caret (UTF-16 `NSRange`), so it is used instead of SwiftUI's `TextEditor`.
struct YAMLTextView: NSViewRepresentable {
    @Binding var text: String
    var caret: CaretRequest?

    func makeCoordinator() -> Coordinator { Coordinator(text: $text) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSTextView.scrollableTextView()
        guard let textView = scroll.documentView as? NSTextView else { return scroll }
        textView.delegate = context.coordinator
        textView.isRichText = false
        textView.importsGraphics = false
        textView.allowsUndo = true
        textView.usesFindBar = true
        textView.isIncrementalSearchingEnabled = true
        textView.isAutomaticQuoteSubstitutionEnabled = false
        textView.isAutomaticDashSubstitutionEnabled = false
        textView.isAutomaticTextReplacementEnabled = false
        textView.isAutomaticSpellingCorrectionEnabled = false
        textView.isContinuousSpellCheckingEnabled = false
        textView.isGrammarCheckingEnabled = false
        textView.isAutomaticLinkDetectionEnabled = false
        textView.isAutomaticDataDetectionEnabled = false
        textView.smartInsertDeleteEnabled = false
        textView.font = .monospacedSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
        textView.textColor = .textColor
        textView.backgroundColor = .textBackgroundColor
        textView.textContainerInset = NSSize(width: 6, height: 8)
        textView.setAccessibilityLabel(L("editor.yaml.accessibility"))
        textView.string = text
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        context.coordinator.text = $text
        guard let textView = scroll.documentView as? NSTextView else { return }
        if textView.string != text {
            // A form edit changed the text: replace it, keeping the selection where possible.
            let selection = textView.selectedRange()
            context.coordinator.isUpdating = true
            let full = NSRange(location: 0, length: (textView.string as NSString).length)
            if textView.shouldChangeText(in: full, replacementString: text), let storage = textView.textStorage {
                // Through the text storage so the form edit can be undone with ⌘Z in the editor.
                storage.replaceCharacters(in: full, with: text)
                textView.didChangeText()
            } else {
                textView.string = text
            }
            textView.font = .monospacedSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
            textView.textColor = .textColor
            context.coordinator.isUpdating = false
            let length = (text as NSString).length
            textView.setSelectedRange(NSRange(location: min(selection.location, length), length: 0))
        }
        if let caret, caret.id != context.coordinator.lastCaretID {
            context.coordinator.lastCaretID = caret.id
            let location = min(max(0, caret.utf16Offset), (textView.string as NSString).length)
            let range = NSRange(location: location, length: 0)
            textView.setSelectedRange(range)
            textView.scrollRangeToVisible(range)
            textView.window?.makeFirstResponder(textView)
            textView.showFindIndicator(for: (textView.string as NSString).lineRange(for: range))
        }
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var text: Binding<String>
        var isUpdating = false
        var lastCaretID: UUID?

        init(text: Binding<String>) {
            self.text = text
        }

        func textDidChange(_ notification: Notification) {
            guard !isUpdating, let textView = notification.object as? NSTextView else { return }
            text.wrappedValue = textView.string
        }
    }
}
