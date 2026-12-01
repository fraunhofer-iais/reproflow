"""Fingerprint probes: what identifies an artifact's content (reproflow hashes the return value)."""
import hashlib
import pickle


def model(path: str) -> dict:
    """The fitted pipeline's learned state: vocabulary, idf weights, coefficients. Not the pickle's
    bytes: scikit-learn's TfidfVectorizer pickles `_stop_words_id`, the memory address of an
    internal object, so two identical models never have identical bytes."""
    with open(path, "rb") as f:
        pipe = pickle.load(f)
    tfidf, logreg = pipe.named_steps["tfidf"], pipe.named_steps["logreg"]

    def digest(array) -> str:
        return hashlib.sha256(array.tobytes()).hexdigest()

    return {"vocabulary": hashlib.sha256(repr(sorted(tfidf.vocabulary_.items())).encode()).hexdigest(),
            "idf": digest(tfidf.idf_), "coef": digest(logreg.coef_), "intercept": digest(logreg.intercept_),
            "classes": [str(c) for c in logreg.classes_]}
