Feature: Observe and recover an individual proof from the library
  Scenario Outline: Reconcile independent evidence
    Given a <prover> invocation with <event>
    When I run the proof with explicit limits
    Then the caller status is <status> and the primary outcome is <primary>
    And another process reads the same record

    Examples:
      | prover | event    | status | primary        |
      | kani   | success  | 0      | pass           |
      | verus  | nonzero  | 7      | infrastructure |
      | kani   | missing  | 0      | infrastructure |
      | verus  | failures | 7      | verifier       |

  Scenario: Repeat one file within a batch
    Given a verus invocation with success
    When I run the proof with explicit limits
    Then a second attempt of the same file has a fresh identity

  Scenario: Lose the reporter after the helper is authorized
    Given a kani invocation with success
    When I run the proof with explicit limits
    Then I can recover the last live generation without relaunching
