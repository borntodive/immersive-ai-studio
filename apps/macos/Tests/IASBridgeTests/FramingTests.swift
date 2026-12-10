import Foundation
import Testing
@testable import IASBridge

// Framing and dispatch over an in-memory transport: no process, fully deterministic.

private let italian = "Velocità, perché è già così: più luce sull'anello di Saturno"

private func makeConnection(_ transport: MemoryTransport) async -> (BridgeConnection, AsyncStream<BridgeEvent>) {
    let (events, continuation) = AsyncStream.makeStream(of: BridgeEvent.self)
    let connection = BridgeConnection(transport: transport, events: continuation, exitGrace: .seconds(1))
    await connection.startReading()
    return (connection, events)
}

private func text(_ line: Data, _ method: String = "m") throws -> String {
    let value: JSONValue = try BridgeClient.decodeResult(line, method: method)
    return try #require(value["text"]?.stringValue)
}

@Suite struct LineFramerTests {
    @Test func splitsOnNewlineByteOnly() {
        var framer = LineFramer()
        let lines = framer.append(Data("{\"a\":\"x\r\u{2028}\u{2029}\u{85}y\"}\n\n{\"b\":1}\n{\"c\"".utf8))
        #expect(lines.map { String(decoding: $0, as: UTF8.self) } == ["{\"a\":\"x\r\u{2028}\u{2029}\u{85}y\"}", "{\"b\":1}"])
        #expect(framer.pendingByteCount == 4)
        #expect(framer.append(Data(":2}\n".utf8)) == [Data("{\"c\":2}".utf8)])
    }

    @Test func reassemblesCharactersSplitAcrossReads() {
        var framer = LineFramer()
        let bytes = Array((italian + "\n").utf8)
        var lines: [Data] = []
        for byte in bytes { lines += framer.append(Data([byte])) }
        #expect(lines.count == 1)
        #expect(String(decoding: lines[0], as: UTF8.self) == italian)
    }

    @Test func dropsOversizedLinesUpToTheirNewline() {
        var framer = LineFramer(maxLineLength: 8)
        var lines = framer.append(Data("0123456789abcdef\nok\n0123".utf8))
        lines += framer.append(Data("456789xyz".utf8))
        lines += framer.append(Data("more\nfine\n".utf8))
        #expect(lines.map { String(decoding: $0, as: UTF8.self) } == ["ok", "fine"])
        #expect(framer.discardedLines == 2)
    }
}

@Suite struct DispatchTests {
    @Test func requestLinesAreSingleJSONLinesWithIntegerIDs() async throws {
        let transport = MemoryTransport()
        let (connection, _) = await makeConnection(transport)
        var sent = transport.requests.makeAsyncIterator()

        async let first = connection.request(method: "hello", params: nil, timeout: .seconds(30))
        let r1 = try decodeRequest(await sent.next())
        #expect(r1.method == "hello")
        #expect(r1.params == nil)
        transport.feed(#"{"id":\#(r1.id),"result":{"text":"ok"}}"# + "\n")
        _ = try await first

        let params: JSONValue = .object(["brief_text": .string("id: x\nname: \"\(italian)\"\n")])
        async let second = connection.request(method: "brief.validate", params: params, timeout: .seconds(30))
        let r2 = try decodeRequest(await sent.next())
        #expect(r2.id == r1.id + 1)
        #expect(r2.params == params)
        transport.feed(#"{"id":\#(r2.id),"result":{"text":"ok"}}"# + "\n")
        _ = try await second
    }

    @Test func matchesOutOfOrderResponsesAndRoutesInterleavedEvents() async throws {
        let transport = MemoryTransport()
        let (connection, events) = await makeConnection(transport)
        var sent = transport.requests.makeAsyncIterator()

        async let a = connection.request(method: "a", params: nil, timeout: .seconds(30))
        async let b = connection.request(method: "b", params: nil, timeout: .seconds(30))
        let first = try decodeRequest(await sent.next())
        let second = try decodeRequest(await sent.next())
        let ids = Dictionary(uniqueKeysWithValues: [first, second].map { ($0.method, $0.id) })
        let idA = try #require(ids["a"]), idB = try #require(ids["b"])

        transport.feed("""
            {"event":"server.ready","data":{"protocol":"1.1.0","pid":1}}
            {"id":\(idB),"result":{"text":"reply b"}}
            {"event":"run.stage","data":{"stage":"tts"}}
            {"id":\(idA),"result":{"text":"reply a"}}
            {"event":"run.finished"}

            """)
        #expect(try text(try await a) == "reply a")
        #expect(try text(try await b) == "reply b")

        var received = events.makeAsyncIterator()
        #expect(await received.next() == BridgeEvent(name: "server.ready", data: .object(["protocol": .string("1.1.0"), "pid": .int(1)])))
        #expect(await received.next() == BridgeEvent(name: "run.stage", data: .object(["stage": .string("tts")])))
        #expect(await received.next() == BridgeEvent(name: "run.finished", data: .null))
    }

    @Test func reassemblesPartialLinesAndSplitUTF8() async throws {
        let transport = MemoryTransport()
        let (connection, events) = await makeConnection(transport)
        var sent = transport.requests.makeAsyncIterator()

        async let reply = connection.request(method: "m", params: nil, timeout: .seconds(30))
        let request = try decodeRequest(await sent.next())
        let wire = "{\"event\":\"note\",\"data\":\"\(italian)\"}\n{\"id\":\(request.id),\"result\":{\"text\":\"\(italian)\"}}\n"
        // One byte per read: every accented character arrives in two separate chunks.
        for byte in Array(wire.utf8) { transport.feed(bytes: [byte]) }

        #expect(try text(try await reply) == italian)
        var received = events.makeAsyncIterator()
        #expect(await received.next() == BridgeEvent(name: "note", data: .string(italian)))
    }

    @Test func ignoresMalformedLinesWithoutFailingPendingRequests() async throws {
        let transport = MemoryTransport()
        let (connection, events) = await makeConnection(transport)
        var sent = transport.requests.makeAsyncIterator()

        async let reply = connection.request(method: "m", params: nil, timeout: .seconds(30))
        let request = try decodeRequest(await sent.next())
        transport.feed("this is not json\n")
        transport.feed("[1,2,3]\n")
        transport.feed("{\"id\":\(request.id)}\n")                       // neither result nor error
        transport.feed("{\"id\":9999,\"result\":{}}\n")                    // unknown id
        transport.feed("{\"id\":\"\(request.id)\",\"result\":{}}\n")       // string id never matches
        transport.feed("{\"id\":null,\"error\":{\"code\":\"parse_error\",\"message\":\"x\"}}\n")
        transport.feed(String(decoding: [0xC3, 0x28, 0x0A], as: UTF8.self)) // invalid UTF-8
        transport.feed(Data([0xFF, 0xFE, 0x0A]).base64EncodedString() + "\n")
        transport.feed(bytes: [0xFF, 0xFE, 0x7B, 0x0A])
        transport.feed("{\"event\":\"still.alive\"}\n")
        transport.feed("{\"id\":\(request.id),\"result\":{\"text\":\"fine\"}}\n")

        #expect(try text(try await reply) == "fine")
        var received = events.makeAsyncIterator()
        #expect(await received.next()?.name == "still.alive")
        #expect(await connection.terminalError == nil)
    }

    @Test func serverErrorObjectBecomesBridgeError() async throws {
        let transport = MemoryTransport()
        let (connection, _) = await makeConnection(transport)
        var sent = transport.requests.makeAsyncIterator()

        let reply = Task { try await connection.request(method: "nope", params: nil, timeout: .seconds(30)) }
        let request = try decodeRequest(await sent.next())
        transport.feed(#"{"id":\#(request.id),"error":{"code":"method_not_found","message":"unknown method 'nope'","data":{"methods":["hello"]}}}"# + "\n")

        await #expect(throws: BridgeError.server(code: "method_not_found", message: "unknown method 'nope'",
                                                 data: .object(["methods": .array([.string("hello")])]))) {
            try await reply.value
        }
        #expect(await connection.terminalError == nil)
    }

    @Test func endOfChannelFailsEveryPendingRequestAndFinishesEvents() async throws {
        let transport = MemoryTransport(exitStatus: 3, stderr: "Traceback: boom")
        let (connection, events) = await makeConnection(transport)
        var sent = transport.requests.makeAsyncIterator()

        let a = Task { try await connection.request(method: "a", params: nil, timeout: .seconds(30)) }
        let b = Task { try await connection.request(method: "b", params: nil, timeout: .seconds(30)) }
        _ = try decodeRequest(await sent.next())
        _ = try decodeRequest(await sent.next())
        transport.feed("{\"event\":\"last\"}\n{\"id\":")   // the child dies in the middle of a line
        transport.endOutput()

        let expected = BridgeError.processExited(status: 3, stderrTail: "Traceback: boom")
        await #expect(throws: expected) { try await a.value }
        await #expect(throws: expected) { try await b.value }
        await #expect(throws: expected) {
            try await connection.request(method: "later", params: nil, timeout: .seconds(30))
        }
        var received = events.makeAsyncIterator()
        #expect(await received.next()?.name == "last")
        #expect(await received.next() == nil)
    }

    @Test func requestTimesOutAndTheChannelStaysUsable() async throws {
        let transport = MemoryTransport()
        let (connection, _) = await makeConnection(transport)
        var sent = transport.requests.makeAsyncIterator()

        await #expect(throws: BridgeError.timeout(method: "slow")) {
            try await connection.request(method: "slow", params: nil, timeout: .milliseconds(50))
        }
        let slow = try decodeRequest(await sent.next())
        #expect(await connection.pendingCount == 0)

        async let next = connection.request(method: "fast", params: nil, timeout: .seconds(30))
        let fast = try decodeRequest(await sent.next())
        transport.feed("{\"id\":\(slow.id),\"result\":{\"text\":\"too late\"}}\n")
        transport.feed("{\"id\":\(fast.id),\"result\":{\"text\":\"on time\"}}\n")
        #expect(try text(try await next) == "on time")
    }

    @Test func cancellingACallerDoesNotCorruptTheChannel() async throws {
        let transport = MemoryTransport()
        let (connection, _) = await makeConnection(transport)
        var sent = transport.requests.makeAsyncIterator()

        let caller = Task { try await connection.request(method: "slow", params: nil, timeout: .seconds(30)) }
        let slow = try decodeRequest(await sent.next())
        caller.cancel()
        await #expect(throws: CancellationError.self) { try await caller.value }
        #expect(await connection.pendingCount == 0)

        async let next = connection.request(method: "fast", params: nil, timeout: .seconds(30))
        let fast = try decodeRequest(await sent.next())
        transport.feed("{\"id\":\(slow.id),\"result\":{\"text\":\"for nobody\"}}\n")
        transport.feed("{\"id\":\(fast.id),\"result\":{\"text\":\"for me\"}}\n")
        #expect(try text(try await next) == "for me")
    }

    @Test func alreadyCancelledCallerNeverSends() async throws {
        let transport = MemoryTransport()
        let (connection, _) = await makeConnection(transport)
        let caller = Task {
            withUnsafeCurrentTask { $0?.cancel() }
            return try await connection.request(method: "never", params: nil, timeout: .seconds(30))
        }
        await #expect(throws: CancellationError.self) { try await caller.value }
        #expect(await connection.pendingCount == 0)
    }
}

@Suite struct ClientOverMemoryTransportTests {
    private func makeClient(_ transport: MemoryTransport) -> BridgeClient {
        BridgeClient(requestTimeout: .seconds(30), shutdownGrace: .seconds(1), exitGrace: .seconds(1)) { transport }
    }

    private static func helloLine(id: Int, protocolVersion: String) -> String {
        #"{"id":\#(id),"result":{"protocol":"\#(protocolVersion)","engine":"0.1.0","capabilities":[],"methods":[],"events":[],"pid":42}}"# + "\n"
    }

    @Test func startRefusesAnotherProtocolMajorAndStopsTheChild() async throws {
        let transport = MemoryTransport()
        let client = makeClient(transport)
        var sent = transport.requests.makeAsyncIterator()

        let started = Task { try await client.start() }
        let hello = try decodeRequest(await sent.next())
        #expect(hello.method == "hello")
        transport.feed(Self.helloLine(id: hello.id, protocolVersion: "2.0.0"))

        await #expect(throws: BridgeError.incompatibleProtocol("2.0.0")) { try await started.value }
        #expect(transport.wasTerminated)
        await #expect(throws: BridgeError.incompatibleProtocol("2.0.0")) { try await client.listPlugins() }
    }

    @Test func callsStartTheClientAndUnwrapResults() async throws {
        let transport = MemoryTransport()
        let client = makeClient(transport)
        var sent = transport.requests.makeAsyncIterator()

        async let plugins = client.listPlugins()
        let hello = try decodeRequest(await sent.next())
        transport.feed(Self.helloLine(id: hello.id, protocolVersion: "1.4.2"))
        let list = try decodeRequest(await sent.next())
        #expect(list.method == "plugins.list")
        transport.feed(#"{"id":\#(list.id),"result":{"plugins":[{"id":"generic","version":"0.1.0","description":"d","templates":[],"generators":[],"validators":1}]}}"# + "\n")
        #expect(try await plugins.map(\.id) == ["generic"])

        async let validation = client.validateBrief(text: "id: x\n", plugins: nil)
        let validate = try decodeRequest(await sent.next())
        #expect(validate.params == .object(["brief_text": .string("id: x\n")]))
        transport.feed(#"{"id":\#(validate.id),"result":{"valid":true,"production_id":"x","issues":[]}}"# + "\n")
        #expect(try await validation == BriefValidation(valid: true, productionID: "x"))

        let withPlugins = Task { try await client.validateBrief(text: "id: y\n", plugins: ["astronomy"]) }
        let validate2 = try decodeRequest(await sent.next())
        #expect(validate2.params?["plugins"] == .array([.string("astronomy")]))
        transport.feed(#"{"id":\#(validate2.id),"result":{"valid":"yes"}}"# + "\n")
        await #expect(throws: BridgeError.malformedMessage("The result of brief.validate does not have the expected shape")) {
            try await withPlugins.value
        }
    }

    @Test func shutdownSendsShutdownClosesAndIsIdempotent() async throws {
        let transport = MemoryTransport()
        let client = makeClient(transport)
        var sent = transport.requests.makeAsyncIterator()

        async let started = client.start()
        let hello = try decodeRequest(await sent.next())
        transport.feed(Self.helloLine(id: hello.id, protocolVersion: "1.1.0"))
        _ = try await started

        async let stopped: Void = client.shutdown()
        let shutdown = try decodeRequest(await sent.next())
        #expect(shutdown.method == "shutdown")
        transport.feed("{\"id\":\(shutdown.id),\"result\":{\"ok\":true}}\n")
        transport.endOutput()
        await stopped
        #expect(await sent.next() == nil) // stdin closed

        await client.shutdown()
        await #expect(throws: BridgeError.closed) { try await client.hello() }
        var events = client.events.makeAsyncIterator()
        #expect(await events.next() == nil)
    }

    @Test func shutdownOfAClientThatNeverStartedIsSafe() async throws {
        let client = BridgeClient(requestTimeout: .seconds(30), shutdownGrace: .seconds(1), exitGrace: .seconds(1)) {
            Issue.record("the transport must not be created")
            return MemoryTransport()
        }
        await client.shutdown()
        await client.shutdown()
        await #expect(throws: BridgeError.closed) { try await client.start() }
        var events = client.events.makeAsyncIterator()
        #expect(await events.next() == nil)
    }
}
