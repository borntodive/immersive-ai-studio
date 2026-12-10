import IASBridge
import StudioKit
import SwiftUI

/// "Approva e spendi": the paid estimate (GPU seconds and EUR for voice, music and render, total,
/// already spent for this run, calibration notice), the month spend from `spend.month` and the only
/// button that starts a paid run. One click = one `run.start` with the total shown. The sheet never
/// changes the brief: cinematic's `approval: approved` is set by the user in the editor.
struct ApprovalSheet: View {
    @Bindable var model: AppModel
    let project: ProjectSummary
    let session: RenderSession
    @Environment(\.dismiss) private var dismiss

    private var brief: BriefReadiness? { model.briefReadiness(project.id) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(L("approval.title")).font(.title2.bold())
            Form {
                content
            }
            .formStyle(.grouped)
            HStack {
                Button(L("approval.refresh")) {
                    if let brief { session.prepareQuote(brief) }
                }
                .disabled(session.isQuoting || brief == nil)
                Spacer()
                Button(L("approval.cancel"), role: .cancel) {
                    session.discardQuote()
                    dismiss()
                }
                    .keyboardShortcut(.cancelAction)
                Button {
                    guard let brief else { return }
                    dismiss()
                    Task { await session.approveAndSpend(brief) }
                } label: {
                    Text(approveTitle)
                }
                .buttonStyle(.borderedProminent)
                .disabled(!blockers.isEmpty || session.quote == nil)
            }
        }
        .padding(20)
        .frame(width: 560)
        .frame(minHeight: 520)
        .task {
            if let brief, session.quote == nil, !session.isQuoting { session.prepareQuote(brief) }
        }
    }

    private var blockers: [ApprovalBlocker] {
        brief.map { session.approvalBlockers($0) } ?? [.engineNotReady]
    }

    private var approveTitle: String {
        if let q = session.quote { return L("approval.approve \(Format.eurPrecise(q.approvedTotalEUR))") }
        return L("approval.approveNoAmount")
    }

    @ViewBuilder private var content: some View {
        if session.isQuoting {
            Section {
                HStack {
                    ProgressView().controlSize(.small)
                    Text(L("approval.estimating"))
                }
            }
        } else if let error = session.quoteError {
            Section {
                Text(L("render.estimate.failed")).foregroundStyle(.orange)
                Text(error).font(.caption.monospaced()).textSelection(.enabled)
            }
        }
        if let q = session.quote {
            Section(L("approval.breakdown")) {
                ComponentRow(label: L("approval.voice"), component: q.estimate.voice)
                ComponentRow(label: L("approval.music"), component: q.estimate.music)
                ComponentRow(label: L("approval.render"), component: q.estimate.render)
                LabeledContent(L("approval.total")) {
                    Text(Format.eurPrecise(q.estimate.totalEUR)).bold()
                }
                LabeledContent(L("approval.runSpent"), value: Format.eurPrecise(q.estimate.runSpentEUR ?? 0))
                if q.estimate.audioUncalibrated {
                    Label(L("approval.uncalibrated"), systemImage: "exclamationmark.triangle")
                        .foregroundStyle(.orange)
                }
                if let budget = q.estimate.productionBudgetEUR {
                    LabeledContent(L("approval.productionBudget"), value: Format.eurPrecise(budget))
                }
            }
            Section(L("approval.month")) {
                if let spend = q.spend {
                    LabeledContent(L("approval.month.total"), value: Format.eurPrecise(spend.totalEUR))
                    LabeledContent(L("approval.month.ledger"), value: Format.eurPrecise(spend.ledgerEUR ?? 0))
                    LabeledContent(L("approval.month.runpod")) {
                        if let usd = spend.runpodUSD {
                            Text(verbatim: usd.formatted(.currency(code: "USD").locale(Locale(identifier: "it_IT"))))
                        } else {
                            Text(L("approval.month.runpodUnknown")).foregroundStyle(.orange)
                        }
                    }
                    LabeledContent(L("approval.month.cap"), value: Format.eurPrecise(spend.monthlyCapEUR))
                    LabeledContent(L("approval.month.remaining"), value: Format.eurPrecise(spend.remainingEUR))
                    if let error = spend.runpodError {
                        Text(error).font(.caption.monospaced()).foregroundStyle(.secondary)
                    }
                } else {
                    Text(L("approval.month.unavailable")).foregroundStyle(.orange)
                    if let error = q.spendError {
                        Text(error).font(.caption.monospaced()).foregroundStyle(.secondary)
                    }
                }
            }
        }
        if !blockers.isEmpty, !session.isQuoting {
            Section(L("approval.blocked")) {
                ForEach(blockers, id: \.self) { blocker in
                    Label(BlockerText.text(blocker), systemImage: "hand.raised")
                        .foregroundStyle(.orange)
                }
            }
        } else if session.quote != nil {
            Section {
                Text(L("approval.explain")).font(.callout).foregroundStyle(.secondary)
            }
        }
    }

    private struct ComponentRow: View {
        let label: String
        let component: EstimateComponent?

        var body: some View {
            LabeledContent(label) {
                if let c = component, c.paid {
                    Text(L("approval.component \(Format.number(c.gpuSeconds ?? 0)) \(Format.eurPrecise(c.eur))"))
                        .monospacedDigit()
                } else {
                    Text(L("approval.component.free")).foregroundStyle(.secondary)
                }
            }
        }
    }
}

/// Italian text of each reason "Approva e spendi" is disabled.
enum BlockerText {
    static func text(_ blocker: ApprovalBlocker) -> String {
        switch blocker {
        case .engineNotReady: return L("blocker.engineNotReady")
        case .engineTooOld: return L("blocker.engineTooOld")
        case .renderNotConfigured: return L("blocker.renderNotConfigured")
        case .audioNotConfigured: return L("blocker.audioNotConfigured")
        case .nothingPaid: return L("blocker.nothingPaid")
        case .briefUnsaved: return L("blocker.briefUnsaved")
        case .briefInvalid: return L("blocker.briefInvalid")
        case .briefNotValidated: return L("blocker.briefNotValidated")
        case .cinematicNotApproved: return L("blocker.cinematicNotApproved")
        case .runActive: return L("blocker.runActive")
        case .ffmpegMissing: return L("blocker.ffmpegMissing")
        case .noDeliveries: return L("blocker.noDeliveries")
        case .noEstimate: return L("blocker.noEstimate")
        case .estimateStale: return L("blocker.estimateStale")
        case .overCaps: return L("blocker.overCaps")
        case .billingUnavailable(let status): return L("blocker.billingUnavailable \(status ?? "?")")
        case .overMonthlyRemaining: return L("blocker.overMonthlyRemaining")
        }
    }
}

/// Short rows of a paid estimate for the render screen.
enum EstimateRows {
    struct Row {
        var name: String
        var label: String
        var value: String
    }

    static func rows(_ e: RunEstimate) -> [Row] {
        var out: [Row] = []
        for (name, label, c) in [("voice", L("approval.voice"), e.voice), ("music", L("approval.music"), e.music),
                                 ("render", L("approval.render"), e.render)] {
            guard let c, c.paid else { continue }
            out.append(Row(name: name, label: label,
                           value: L("approval.component \(Format.number(c.gpuSeconds ?? 0)) \(Format.eurPrecise(c.eur))")))
        }
        return out
    }
}
