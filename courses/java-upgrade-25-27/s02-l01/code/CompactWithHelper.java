// JDK 25 (JEP 512) — Instance fields, helper methods, and optional args
String label = "Migration Check";

String formatReport(List<String> items) {
    return label + ": " + String.join(", ", items);
}

void main(String[] args) {
    var targets = args.length > 0 ? List.of(args) : List.of("JDK 25 LTS", "JDK 27");
    IO.println(formatReport(targets));
}
