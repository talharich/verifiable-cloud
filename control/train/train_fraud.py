import json, numpy as np, pandas as pd
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import classification_report

S = 1 << 16   # fixed-point scale 2^16
df = pd.read_csv("control/train/data/creditcard.csv")
cols = [c for c in df.columns if c not in ("Time", "Class")]   # V1..V28, Amount
X, y = df[cols].values, df["Class"].values
Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.2, stratify=y, random_state=42)

sc = StandardScaler().fit(Xtr)
clf = LogisticRegression(class_weight="balanced", max_iter=2000).fit(sc.transform(Xtr), ytr)
pred = clf.predict(sc.transform(Xte))
print(classification_report(yte, pred, digits=3))   # quote precision + recall, not accuracy

# Fold the scaler in: sum(c*(x-m)/s) + b = sum((c/s)*x) + (b - sum(c*m/s))
w = clf.coef_[0] / sc.scale_
b = clf.intercept_[0] - np.sum(clf.coef_[0] * sc.mean_ / sc.scale_)
W = np.round(w * S).astype(np.int64)          # weights scaled by S
B = int(round(b * S * S))                     # bias scaled by S*S (same as w*x)

def fixed_verdict(x):
    xi = np.round(x * S).astype(np.int64)     # features scaled by S
    return int(int(np.dot(W, xi)) + B >= 0)    # logit >= 0 means fraud

fx = np.array([fixed_verdict(x) for x in Xte])
print("fixed-point matches sklearn on", round((fx == pred).mean() * 100, 3), "% of test rows")

json.dump({"scale_bits": 16, "features": cols, "weights": W.tolist(), "bias_s2": B,
           "rule": "fraud if dot(weights, round(x*2^16)) + bias_s2 >= 0"},
          open("guests/fraud/weights.json", "w"), indent=1)

# Test set for Part 1: every fraud row in the test split + 400 normal rows
idx = np.concatenate([np.where(yte == 1)[0], np.where(yte == 0)[0][:400]])
json.dump([{"x": np.round(Xte[i] * S).astype(np.int64).tolist(), "label": int(yte[i]),
            "sklearn": int(pred[i]), "fixed": int(fx[i])} for i in idx],
          open("guests/fraud/test_transactions.json", "w"))