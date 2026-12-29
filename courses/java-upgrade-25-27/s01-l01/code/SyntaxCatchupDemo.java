import java.util.List;

public class SyntaxCatchupDemo {
    enum Tier { FREE, PRO, ENTERPRISE }

    public static void main(String[] args) {
        var tiers = List.of(Tier.FREE, Tier.PRO, Tier.ENTERPRISE);
        for (var tier : tiers) {
            int limit = switch (tier) {
                case FREE -> 100;
                case PRO -> 10_000;
                case ENTERPRISE -> {
                    yield 1_000_000;
                }
            };
            String json = """
                {"tier":"%s","limit":%d}
                """.formatted(tier, limit).strip();
            System.out.println(json);
        }
    }
}
