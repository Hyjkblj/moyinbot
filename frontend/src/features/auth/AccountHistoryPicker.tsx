import type { RememberedLoginAccount } from "./rememberedAccount";
import type { AuthRole } from "./authApi";

export type SavedLoginAccount = RememberedLoginAccount & { accountType: AuthRole };

export function AccountHistoryPicker({
  accounts,
  onForget,
  onSelect,
}: {
  accounts: SavedLoginAccount[];
  onForget: (account: SavedLoginAccount) => void;
  onSelect: (account: SavedLoginAccount) => void;
}) {
  return (
    <div aria-label="历史账号" className="account-history-picker" role="list">
      {accounts.map((account) => {
        const identifierLabel = account.accountType === "teacher" ? "工号" : "学号";
        return (
        <div className="account-history-option" key={`${account.accountType}:${account.identifier}`} role="listitem">
          <button
            aria-label={`${account.name}，${identifierLabel} ${account.identifier}`}
            className="account-history-select"
            onClick={() => onSelect(account)}
            type="button"
          >
            <strong>{account.name}</strong>
            <small>{identifierLabel}：{account.identifier}</small>
          </button>
          <button
            aria-label={`删除历史账号 ${account.name}`}
            className="account-history-forget"
            onClick={() => onForget(account)}
            title="删除历史记录"
            type="button"
          >
            ×
          </button>
        </div>
        );
      })}
    </div>
  );
}
