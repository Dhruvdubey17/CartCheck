import { describe, expect, it } from "vitest";
import { day, dollars, freshness, readLink, seen } from "./format";

describe("dollars", () => {
  it("prints cents as dollars", () => {
    expect(dollars(1517)).toBe("$15.17");
    expect(dollars(5)).toBe("$0.05");
    expect(dollars(-100)).toBe("-$1.00");
  });
});

describe("day", () => {
  it("prints a date as a short weekday and day, in local time", () => {
    expect(day("2026-12-17")).toBe("Thu, Dec 17");
  });
});

describe("seen", () => {
  it("puts the age into a sighting label", () => {
    expect(seen("seen here", 6)).toBe("seen here, 6 days ago");
    expect(seen("seen at another Trader Joe's", 13)).toBe("seen at another Trader Joe's, 13 days ago");
    expect(seen("seen here", 0)).toBe("seen here, today");
    expect(seen("seen here", 1)).toBe("seen here, yesterday");
  });

  it("leaves an estimate's label as it is", () => {
    expect(seen("store index times the BLS U.S. average", null)).toBe(
      "store index times the BLS U.S. average",
    );
  });
});

describe("freshness", () => {
  it("ranks a price by how directly it was seen", () => {
    expect(freshness("seen here")).toBe("here");
    expect(freshness("seen at another Star Market")).toBe("chain");
    expect(freshness("store index times the all-store average")).toBe("estimate");
  });
});

describe("readLink", () => {
  it("reads the person and key from the link's fragment", () => {
    expect(readLink("#person=maya&key=abc123")).toEqual({ person: "maya", key: "abc123" });
  });

  it("gives nothing when either is missing", () => {
    expect(readLink("")).toBeNull();
    expect(readLink("#person=maya")).toBeNull();
  });
});
