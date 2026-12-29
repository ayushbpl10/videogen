public class FlexibleConstructorsDemo {
    static class Account {
        final String owner;
        final long cents;

        Account(String owner, long cents) {
            // Prologue: validate & normalize BEFORE setting fields or running parent logic
            if (owner == null || owner.isBlank()) {
                throw new IllegalArgumentException("owner must not be blank");
            }
            if (cents < 0) {
                throw new IllegalArgumentException("balance must be >= 0");
            }
            this.owner = owner.trim();
            this.cents = cents;
        }
    }

    static class SavingsAccount extends Account {
        final int interestBps;

        SavingsAccount(String owner, long cents, int interestBps) {
            // JEP 513 prologue: fail fast BEFORE invoking super(...)!
            if (interestBps < 0 || interestBps > 2000) {
                throw new IllegalArgumentException("interestBps out of range: " + interestBps);
            }
            String normalizedOwner = owner == null ? "" : owner.strip();
            // Even allowed to initialize current class uninitialized fields before super(...)
            this.interestBps = interestBps;
            super(normalizedOwner, cents);
        }
    }

    public static void main(String[] args) {
        var acct = new SavingsAccount("  Ada  ", 10_000, 450);
        System.out.println("Created: " + acct.owner + " | cents=" + acct.cents + " | bps=" + acct.interestBps);
    }
}
