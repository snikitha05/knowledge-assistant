from app.ingestion.dedup import content_hash, hamming, sha256_bytes, simhash

POLICY = (
    "Employees receive 25 working days of annual leave per year plus public holidays. "
    "Leave rises by one day for every two full years of service up to thirty days. "
    "Up to five unused days may be carried over and must be used by 31 March. "
    "Requests are made in PeopleHub and approved by your manager within five working days. "
)


def test_sha256_of_bytes():
    assert sha256_bytes(b"abc").startswith("ba7816bf")


def test_content_hash_ignores_formatting():
    assert content_hash("Hello,   World!\n") == content_hash("hello world")
    assert content_hash("hello world") != content_hash("hello there")


def test_simhash_near_duplicate_is_close():
    edited = POLICY * 3 + "Contact HR."
    assert hamming(simhash(POLICY * 3), simhash(edited)) <= 3


def test_simhash_different_documents_are_far():
    other = (
        "The VPN client NorthConnect must be installed from the self-service portal. "
        "Sign in with your company account and approve the MFA prompt on your phone. "
    ) * 3
    assert hamming(simhash(POLICY * 3), simhash(other)) > 10


def test_simhash_fits_postgres_bigint():
    for text in (POLICY, "x y z", "another short text here"):
        value = simhash(text)
        assert -(2**63) <= value < 2**63
    assert simhash("") == 0
