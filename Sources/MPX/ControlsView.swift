import AppKit
import CoreText
import PlayerLogic

private final class CentredButtonCell: NSButtonCell {
    override func imageRect(forBounds rect: NSRect) -> NSRect {
        let size = super.imageRect(forBounds: rect).size
        return NSRect(x: rect.midX - size.width / 2, y: rect.midY - size.height / 2,
                      width: size.width, height: size.height)
    }
    override func titleRect(forBounds rect: NSRect) -> NSRect {
        let size = super.titleRect(forBounds: rect).size
        return NSRect(x: rect.minX + 8, y: rect.midY - size.height / 2,
                      width: rect.width - 16, height: size.height)
    }
}

class OverlayButton: NSButton {
    private var hoverTracking: NSTrackingArea?
    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let hoverTracking { removeTrackingArea(hoverTracking) }
        hoverTracking = NSTrackingArea(rect: .zero,
            options: [.mouseEnteredAndExited, .activeInKeyWindow, .inVisibleRect], owner: self)
        addTrackingArea(hoverTracking!)
    }
    override func mouseEntered(with event: NSEvent) {
        wantsLayer = true
        layer?.cornerRadius = min(bounds.width, bounds.height) / 2
        layer?.backgroundColor = NSColor.white.withAlphaComponent(0.10).cgColor
    }
    override func mouseExited(with event: NSEvent) {
        layer?.backgroundColor = NSColor.clear.cgColor
    }
}

final class SymbolButton: OverlayButton {
    override var alignmentRectInsets: NSEdgeInsets { NSEdgeInsetsZero }
    var actionHandler: (() -> Void)?
    /// Receives ±5 steps from scrolling over the button, when set.
    var scrollHandler: ((Double) -> Void)?
    private var scrollAccumulator: CGFloat = 0

    init(symbol: String, label: String, size: CGFloat = 20) {
        super.init(frame: .zero)
        cell = CentredButtonCell()
        isBordered = false
        bezelStyle = .regularSquare
        imagePosition = .imageOnly
        focusRingType = .none
        contentTintColor = .white
        alphaValue = 1
        wantsLayer = true
        setSymbol(symbol, size: size)
        toolTip = label
        setAccessibilityLabel(label)
        target = self
        action = #selector(performAction)
        translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([widthAnchor.constraint(equalToConstant: 44), heightAnchor.constraint(equalToConstant: 44)])
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    func setSymbol(_ symbol: String, size: CGFloat = 20) {
        image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?.withSymbolConfiguration(
            NSImage.SymbolConfiguration(pointSize: size, weight: .regular))
    }
    override func highlight(_ flag: Bool) {
        super.highlight(flag)
        layer?.transform = CATransform3DMakeTranslation(0, flag ? -1 : 0, 0)
    }
    @objc private func performAction() { actionHandler?() }
    override func scrollWheel(with event: NSEvent) {
        guard let scrollHandler else { return super.scrollWheel(with: event) }
        let delta = event.hasPreciseScrollingDeltas ? event.scrollingDeltaY : event.scrollingDeltaY * 10
        scrollAccumulator += event.isDirectionInvertedFromDevice ? -delta : delta
        while abs(scrollAccumulator) >= 12 {
            let step: CGFloat = scrollAccumulator > 0 ? 1 : -1
            scrollAccumulator -= step * 12
            scrollHandler(Double(step) * 5)
        }
        if event.phase == .ended || event.momentumPhase == .ended { scrollAccumulator = 0 }
    }
}

private final class TimeButton: OverlayButton {
    private var textLine: CTLine {
        CTLineCreateWithAttributedString(NSAttributedString(string: title,
            attributes: [.font: font ?? NSFont.systemFont(ofSize: 13), .foregroundColor: NSColor.white]))
    }
    func width(for font: NSFont) -> CGFloat {
        let line = CTLineCreateWithAttributedString(NSAttributedString(string: title, attributes: [.font: font]))
        let ink = CTLineGetBoundsWithOptions(line, .useGlyphPathBounds)
        // Pill-shaped hover target with 10 points either side of the text.
        return ceil(ink.width) + 20
    }
    override func draw(_ dirtyRect: NSRect) {
        guard let context = NSGraphicsContext.current?.cgContext else { return }
        let line = textLine
        let ink = CTLineGetBoundsWithOptions(line, .useGlyphPathBounds)
        context.saveGState()
        if isFlipped {
            context.translateBy(x: 0, y: bounds.height)
            context.scaleBy(x: 1, y: -1)
        }
        context.textMatrix = .identity
        context.textPosition = CGPoint(x: bounds.midX - ink.midX, y: bounds.midY - ink.midY)
        CTLineDraw(line, context)
        context.restoreGState()
    }
    override var alignmentRectInsets: NSEdgeInsets { NSEdgeInsetsZero }
    override init(frame: NSRect) { super.init(frame: frame); cell = CentredButtonCell() }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    override func highlight(_ flag: Bool) {
        super.highlight(flag)
        layer?.transform = CATransform3DMakeTranslation(0, flag ? -1 : 0, 0)
    }
}

/// A single-row timeline bar: play, elapsed time, the seek track, remaining
/// time and utilities. The seek line itself is a sibling ProgressView that the
/// window controller places over `trackFrame`.
final class ControlsView: NSView {
    static let rowHeight: CGFloat = 44
    static let minimumTrackWidth: CGFloat = 96
    let play = SymbolButton(symbol: "play.fill", label: "Play / Pause (Space)", size: 19)
    let tracksButton = SymbolButton(symbol: "captions.bubble", label: "Audio and Subtitles", size: 17)
    let volume = SymbolButton(symbol: "speaker.wave.2.fill", label: "Mute / Unmute (M)", size: 17)
    let fullscreen = SymbolButton(symbol: "arrow.up.left.and.arrow.down.right", label: "Toggle Full Screen (Control–Command–F)", size: 15)
    private let elapsed = TimeButton(title: "0:00", target: nil, action: nil)
    private let remaining = TimeButton(title: "−0:00", target: nil, action: nil)
    private var tracking: NSTrackingArea?
    private var showsTotal = false
    private var state = PlaybackSnapshot()
    private var displayed = 0.0
    var hasTrackChoices = false { didSet { if oldValue != hasTrackChoices { needsLayout = true } } }
    private(set) var trackFrame = NSRect.zero
    var timeFrame: NSRect { elapsed.frame }
    var remainingFrame: NSRect? { remaining.isHidden ? nil : remaining.frame }
    var visibleButtons: [SymbolButton] { [play, tracksButton, volume, fullscreen].filter { !$0.isHidden } }
    var hoverChanged: ((Bool) -> Void)?
    var timeClicked: (() -> Void)?
    private(set) var isHovered = false

    init(toggle: @escaping () -> Void, full: @escaping () -> Void, mute: @escaping () -> Void,
         volumeStep: @escaping (Double) -> Void = { _ in }, tracks: @escaping (NSView) -> Void = { _ in }) {
        super.init(frame: .zero)
        wantsLayer = true
        play.actionHandler = toggle
        fullscreen.actionHandler = full
        volume.actionHandler = mute
        volume.scrollHandler = volumeStep
        volume.toolTip = "Click to mute / unmute · Scroll or Up / Down for volume · Mute: M"
        tracksButton.actionHandler = { [unowned self] in tracks(self.tracksButton) }
        tracksButton.isHidden = true

        for (button, label) in [(elapsed, "Elapsed time. Click to go to a time."),
                                (remaining, "Remaining time. Click to show the total duration.")] {
            button.isBordered = false
            button.font = .monospacedDigitSystemFont(ofSize: 12, weight: .medium)
            button.contentTintColor = .white
            button.focusRingType = .none
            button.wantsLayer = true
            button.setAccessibilityLabel(label)
            button.target = self
            addSubview(button)
        }
        elapsed.toolTip = "Go to Time… (Shift–Command–G)"
        elapsed.action = #selector(goToTime)
        remaining.toolTip = "Show remaining or total time"
        remaining.action = #selector(toggleRemaining)
        for button in [play, tracksButton, volume, fullscreen] { addSubview(button) }
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    @objc private func goToTime() { timeClicked?() }
    @objc private func toggleRemaining() { showsTotal.toggle(); refreshTime() }

    /// Items collapse in a fixed order, keeping 44-point targets, so the seek
    /// track never shrinks below a usable width: remaining time, then the
    /// track menu, then elapsed time.
    override func layout() {
        super.layout()
        let height = Self.rowHeight
        let font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        let elapsedWidth = elapsed.width(for: font)
        let remainingWidth = remaining.width(for: font)
        var showRemaining = true, showTracks = hasTrackChoices, showElapsed = true
        func fixedWidth() -> CGFloat {
            height * CGFloat(3 + (showTracks ? 1 : 0)) + (showElapsed ? elapsedWidth : 0) + (showRemaining ? remainingWidth : 0)
        }
        if bounds.width - fixedWidth() < Self.minimumTrackWidth { showRemaining = false }
        if bounds.width - fixedWidth() < Self.minimumTrackWidth { showTracks = false }
        if bounds.width - fixedWidth() < Self.minimumTrackWidth { showElapsed = false }
        remaining.isHidden = !showRemaining
        tracksButton.isHidden = !showTracks
        elapsed.isHidden = !showElapsed

        play.frame = NSRect(x: 0, y: 0, width: height, height: height)
        var x = play.frame.maxX
        elapsed.frame = NSRect(x: x, y: 0, width: showElapsed ? elapsedWidth : 0, height: height)
        x = elapsed.frame.maxX
        var right = bounds.width
        for button in [fullscreen, volume] + (showTracks ? [tracksButton] : []) {
            right -= height
            button.frame = NSRect(x: right, y: 0, width: height, height: height)
        }
        remaining.frame = NSRect(x: right - (showRemaining ? remainingWidth : 0), y: 0,
                                 width: showRemaining ? remainingWidth : 0, height: height)
        right = remaining.frame.minX
        trackFrame = NSRect(x: x, y: 0, width: max(0, right - x), height: height)
    }

    func update(_ state: PlaybackSnapshot, displayedPosition: Double? = nil) {
        self.state = state
        displayed = displayedPosition ?? state.position
        play.setSymbol(state.paused ? "play.fill" : "pause.fill", size: 19)
        play.setAccessibilityLabel(state.paused ? "Play" : "Pause")
        refreshTime()
        volume.setSymbol(Self.volumeSymbol(volume: state.volume, muted: state.muted), size: 17)
        volume.setAccessibilityLabel(state.muted ? "Unmute (volume \(Int(state.volume))%)" : "Mute (volume \(Int(state.volume))%)")
    }

    private func refreshTime() {
        let duration = state.duration
        let elapsedText = PlaybackTime.display(displayed, duration: duration)
        let remainingText = showsTotal ? PlaybackTime.display(duration, duration: duration)
            : "−" + PlaybackTime.display(max(0, duration - displayed), duration: duration)
        if elapsed.title != elapsedText || remaining.title != remainingText {
            let resized = elapsed.title.count != elapsedText.count || remaining.title.count != remainingText.count
            elapsed.title = elapsedText
            remaining.title = remainingText
            if resized { needsLayout = true }
        }
    }

    func setFullscreen(_ value: Bool) {
        fullscreen.setSymbol(value ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right", size: 15)
    }

    static func volumeSymbol(volume: Double, muted: Bool) -> String {
        if muted || volume <= 0 { return "speaker.slash.fill" }
        if volume <= 25 { return "speaker.fill" }
        if volume <= 50 { return "speaker.wave.1.fill" }
        if volume <= 75 { return "speaker.wave.2.fill" }
        return "speaker.wave.3.fill"
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let tracking { removeTrackingArea(tracking) }
        tracking = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeInKeyWindow, .inVisibleRect], owner: self)
        addTrackingArea(tracking!)
    }
    override func mouseEntered(with event: NSEvent) { isHovered = true; hoverChanged?(true) }
    override func mouseExited(with event: NSEvent) { isHovered = false; hoverChanged?(false) }
}

final class PlayerSurface: NSView {
    weak var player: PlayerWindowController?
    private var tracking: NSTrackingArea?
    private var clickStart: NSPoint?
    private var clickPanelFrame: NSRect?
    private var clickCount = 0
    private var playbackBeforeClick: Bool?
    override var acceptsFirstResponder: Bool { true }

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.black.cgColor
        registerForDraggedTypes([.fileURL])
        setAccessibilityLabel("Video")
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let tracking { removeTrackingArea(tracking) }
        tracking = NSTrackingArea(rect: .zero, options: [.mouseMoved, .mouseEnteredAndExited, .activeInKeyWindow, .inVisibleRect], owner: self)
        addTrackingArea(tracking!)
    }
    override func mouseMoved(with event: NSEvent) { player?.showControls() }
    override func mouseEntered(with event: NSEvent) { player?.showControls() }
    override func mouseExited(with event: NSEvent) { player?.pointerLeft() }
    func isVideoClick(_ event: NSEvent) -> Bool {
        let point = convert(event.locationInWindow, from: nil)
        return !event.modifierFlags.contains(.control) && bounds.contains(point)
            && player?.visibleControlsPanelFrame?.contains(point) != true
    }
    override func mouseDown(with event: NSEvent) {
        let eligible = isVideoClick(event)
        if event.clickCount != 2 || !eligible { cancelPlaybackClick() }
        let point = convert(event.locationInWindow, from: nil)
        // Revealing the controls must not invalidate a press on uncovered video.
        let panel = player?.visibleControlsPanelFrame
        window?.makeFirstResponder(self)
        player?.showControls()
        guard eligible, (1...2).contains(event.clickCount) else { return }
        clickStart = point
        clickPanelFrame = panel
        clickCount = event.clickCount
    }
    override func mouseDragged(with event: NSEvent) {
        guard let start = clickStart else { return }
        let point = convert(event.locationInWindow, from: nil)
        if !bounds.contains(point) || hypot(point.x - start.x, point.y - start.y) >= 4 {
            cancelPlaybackClick()
            // Dragging the video moves the window, since its title bar is usually hidden.
            if let window, !window.styleMask.contains(.fullScreen) { window.performDrag(with: event) }
        }
    }
    override func mouseUp(with event: NSEvent) {
        guard let start = clickStart else { return }
        let point = convert(event.locationInWindow, from: nil)
        let count = clickCount
        let panel = clickPanelFrame
        let originalPause = playbackBeforeClick
        cancelPlaybackClick()
        guard bounds.contains(point), panel?.contains(point) != true,
              hypot(point.x - start.x, point.y - start.y) < 4 else { return }
        if count == 2 {
            if let originalPause { player?.restorePlayback(paused: originalPause) }
            player?.toggleFullscreen()
        } else {
            // Act immediately; a second click restores this state explicitly.
            playbackBeforeClick = player?.togglePlayback()
        }
    }
    func cancelPlaybackClick() {
        playbackBeforeClick = nil
        clickStart = nil
        clickPanelFrame = nil
        clickCount = 0
    }
    override func viewWillMove(toWindow newWindow: NSWindow?) {
        cancelPlaybackClick()
        super.viewWillMove(toWindow: newWindow)
    }
    override func magnify(with event: NSEvent) {
        cancelPlaybackClick()
        let position = convert(event.locationInWindow, from: nil)
        player?.zoom(by: max(0.01, 1 + event.magnification), anchor: CGPoint(x: position.x, y: bounds.height - position.y))
    }
    override func scrollWheel(with event: NSEvent) {
        cancelPlaybackClick()
        player?.pan(x: event.scrollingDeltaX, y: event.scrollingDeltaY)
    }
    override func layout() { super.layout(); player?.viewportChanged(bounds.size) }
    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        return droppedURL(sender) == nil ? [] : .copy
    }
    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool { droppedURL(sender) != nil }
    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard let url = droppedURL(sender) else { return false }
        player?.open(url)
        return true
    }
    private func droppedURL(_ sender: NSDraggingInfo) -> URL? {
        (sender.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL])?.first
    }
}

final class PlayerWindow: NSWindow {
    override func sendEvent(_ event: NSEvent) {
        if [.leftMouseDown, .rightMouseDown, .otherMouseDown, .keyDown].contains(event.type),
           let player = windowController as? PlayerWindowController {
            // Preserve the first click's state only for a second click on video.
            if event.type != .leftMouseDown || event.clickCount != 2 || !player.surface.isVideoClick(event) {
                player.surface.cancelPlaybackClick()
            }
        }
        if (event.type == .keyDown || event.type == .keyUp), !(firstResponder is NSTextView),
           let player = windowController as? PlayerWindowController, player.handleKey(event) { return }
        super.sendEvent(event)
    }
}
