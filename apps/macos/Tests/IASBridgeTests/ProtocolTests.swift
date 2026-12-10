import Foundation
import Testing
@testable import IASBridge

@Test func validationDecodesTheWireFormat() throws {
    let json = #"{"valid":false,"production_id":"x","issues":[{"severity":"error","code":"brief.reference","message":"scene s1: unknown environment e1","path":"/scenes/0/environment","line":5,"column":18,"origin":"brief"}]}"#
    let v = try JSONDecoder().decode(BriefValidation.self, from: Data(json.utf8))
    #expect(v.productionID == "x")
    #expect(v.issues.first?.line == 5)
    #expect(v.issues.first?.severity == .error)
}

@Test func helloDecodesTheProtocolField() throws {
    let json = #"{"protocol":"1.1.0","engine":"0.1.0","capabilities":["a"],"methods":["hello"],"events":[],"pid":7}"#
    let h = try JSONDecoder().decode(HelloResult.self, from: Data(json.utf8))
    #expect(h.protocolVersion == "1.1.0")
}

@Test func jsonValueRoundTrips() throws {
    let v: JSONValue = .object(["a": .array([.int(1), .double(1.5), .string("x"), .null, .bool(true)])])
    let back = try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(v))
    #expect(back == v)
}
