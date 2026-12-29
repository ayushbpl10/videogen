// JDK 25 (JEP 512) — Compact Source File + Instance Main Method
// Implicitly imports `module java.base;` and wraps members in an implicit class.
// `java.lang.IO` is visible automatically; its static methods are NOT implicitly static-imported.
void main() {
    var versions = List.of("Java 8", "Java 17", "Java 21", "Java 25 LTS");
    IO.println("Upgrading path: " + String.join(" -> ", versions));
}
