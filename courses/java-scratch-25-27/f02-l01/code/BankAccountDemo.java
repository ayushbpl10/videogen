public class BankAccountDemo {
    static final class BankAccount {
        private final String owner;
        private long balanceCents;

        BankAccount(String owner, long initialCents) {
            if (owner == null || owner.isBlank()) throw new IllegalArgumentException("owner required");
            if (initialCents < 0) throw new IllegalArgumentException("initial balance >= 0");
            this.owner = owner.strip();
            this.balanceCents = initialCents;
        }

        void deposit(long cents) {
            if (cents <= 0) throw new IllegalArgumentException("deposit must be > 0");
            balanceCents += cents;
        }

        long balanceCents() { return balanceCents; }
        String owner() { return owner; }
    }

    public static void main(String[] args) {
        var acct = new BankAccount("Ada", 5_000);
        acct.deposit(2_500);
        System.out.println(acct.owner() + " balance cents = " + acct.balanceCents());
    }
}
